import {
  AlarmClock,
  Ban,
  Bell,
  CalendarClock,
  Check,
  ClipboardList,
  Clock,
  Copy,
  Fingerprint,
  Loader2,
  Mail,
  Pencil,
  Play,
  Repeat,
  Share2,
  ShieldCheck,
  ShieldOff,
  Smartphone,
  Square,
  Webhook,
  X,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "../api";
import { Avatar } from "../components/Avatar";
import { AvatarShareSheet } from "../components/AvatarShareSheet";
import { ApprovalCard, RiskBadge, grantSubject, scopeLabel, toolIcon } from "../components/Cards";
import { noteStopped } from "../components/Feedback";
import { LoadError } from "../components/LoadError";
import { Sheet } from "../components/Sheet";
import { SentinelReviewSettings } from "../components/SentinelReviewSettings";
import { SentinelReviewRow } from "../components/SentinelReviewRow";
import { intlLocale, localReason, useT } from "../i18n";
import { useStore } from "../store";
import type {
  ActivityData,
  AuditEntry,
  Grant,
  Reminder,
  ReminderKind,
  RiskLevel,
  Trigger,
  TriggerKind,
  TriggersData,
  UpcomingData,
} from "../types";
import { cx, relativeTime, timeShort } from "../util";
import { describeCadence } from "../goals";

type Pane = 0 | 1 | 2 | 3;

/**
 * Tap the face: Muse's agent page, the way the Android app draws it — the face with its pen
 * badge, the name, "online" (or what it is doing), and four panes under a glyph switch: what
 * it did (the activity log), the approvals it holds (what is waiting for you, then the standing
 * permissions), its daily work (background passes, reminders, routines, triggers), and its
 * soul & memory.
 */
export function MuseSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { state, setTab, draft, toast } = useStore();
  const [pane, setPane] = useState<Pane>(0);
  const [pen, setPen] = useState(false);
  const [share, setShare] = useState(false);
  const [stopping, setStopping] = useState(false);
  const name = state.profile?.name ?? "nanoMuse";
  const pending = state.pendingApprovals.length;
  const t = useT();

  useEffect(() => {
    if (open) {
      setPane(pending > 0 ? 1 : 0);
      setPen(false);
      setShare(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const go = (tab: "memory" | "you" | "avatar", hash?: string) => {
    onClose();
    if (hash) history.replaceState(null, "", `${window.location.pathname}${window.location.search}#${hash}`);
    setTab(tab);
  };
  const working = state.status.state === "working";
  const statusLine =
    pending > 0 ? (pending > 1 ? t("{n} approvals waiting for you", { n: pending }) : t("1 approval waiting for you"))
    : working ? state.status.detail || t("On it")
    : state.status.state === "waiting" ? t("Waiting for you")
    : t("online");
  const stop = async () => {
    setStopping(true);
    try {
      const thread = state.status.thread || "main";
      const r = await api.stopThread(thread);
      if (!r.ok) toast(t("Nothing to stop"));
      else noteStopped(thread); // the chat asks why, once, where its cards go
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setStopping(false);
    }
  };

  const panes: Array<{ icon: ReactNode; label: string; badge?: number }> = [
    { icon: <ClipboardList size={22} />, label: t("Activity") },
    { icon: <ShieldCheck size={22} />, label: t("Approvals"), badge: pending },
    { icon: <Clock size={22} />, label: t("Daily") },
    { icon: <Fingerprint size={22} />, label: t("Soul & memory") },
  ];

  return (
    <Sheet open={open} onClose={onClose}>
      <div className="relative flex flex-col items-center px-1 pb-3 text-center">
        {/* the phone's top-right button: the face on a card, to share */}
        <button
          type="button"
          aria-label={t("Share avatar")}
          title={t("Share avatar")}
          onClick={() => setShare(true)}
          className="absolute right-0 top-0 flex h-9 w-9 items-center justify-center rounded-full bg-surface-2/70 text-fg hover:bg-surface-2"
        >
          <Share2 size={16} />
        </button>
        <div className="relative">
          <Avatar profile={state.profile} status={state.status} size={72} />
          {/* the pen badge, bottom-right of the face: the look, the name, the studio */}
          <button
            type="button"
            aria-label={t("Edit")}
            aria-expanded={pen}
            onClick={() => setPen((v) => !v)}
            className="absolute -bottom-0.5 -right-0.5 flex h-6 w-6 items-center justify-center rounded-full bg-surface text-fg shadow-[0_1px_4px_rgba(0,0,0,0.18)] hover:bg-surface-2 dark:border dark:border-border"
          >
            <Pencil size={13} />
          </button>
          {pen && (
            <div className="absolute left-1/2 top-full z-20 mt-2 w-56 -translate-x-1/2 overflow-hidden rounded-2xl border border-border/70 bg-surface py-1 text-left text-[14px] shadow-lg">
              <button
                type="button"
                onClick={() => {
                  // the phone's "Change avatar": the sentence is put in the chat box to finish
                  draft(t("Change your avatar to "));
                  onClose();
                  setTab("chat");
                }}
                className="block w-full px-4 py-2.5 text-left hover:bg-surface-2"
              >
                {t("Change avatar")}
              </button>
              <button type="button" onClick={() => go("you", "who")} className="block w-full px-4 py-2.5 text-left hover:bg-surface-2">
                {t("Edit name")}
              </button>
              <button type="button" onClick={() => go("avatar")} className="block w-full px-4 py-2.5 text-left text-muted hover:bg-surface-2">
                {t("Avatar studio…")}
              </button>
            </div>
          )}
        </div>
        <div className="mt-2.5 text-[21px] font-semibold leading-[26px]">{name}</div>
        <div className={cx("mt-0.5 flex items-center gap-1.5 text-[14px]", working || pending > 0 ? "text-fg" : "text-muted")}>
          {working && <Loader2 size={13} className="animate-spin text-accent" />}
          <span className="line-clamp-2">{statusLine}</span>
        </div>
        {(working || state.status.state === "waiting") && (
          <button
            type="button"
            onClick={() => void stop()}
            disabled={stopping}
            className="mt-2.5 inline-flex items-center gap-1.5 rounded-full bg-fg px-4 py-1.5 text-[13.5px] font-semibold text-bg transition active:scale-95 disabled:opacity-60"
          >
            <Square size={12} fill="currentColor" /> {t("Stop")}
          </button>
        )}
      </div>

      {/* Muse's four-way switch: glyphs on a bar, a pill under the current one */}
      <div role="tablist" className="mb-5 flex rounded-2xl bg-surface-2/60 p-1">
        {panes.map((p, i) => (
          <button
            key={p.label}
            type="button"
            role="tab"
            aria-selected={pane === i}
            aria-label={p.label}
            title={p.label}
            onClick={() => setPane(i as Pane)}
            className={cx("relative flex h-11 flex-1 items-center justify-center rounded-[13px] text-fg transition", pane === i && "bg-surface shadow-sm")}
          >
            {p.icon}
            {p.badge ? (
              <span className="absolute right-1.5 top-1 flex h-[17px] min-w-[17px] items-center justify-center rounded-full bg-rose-500 px-1 text-[10px] font-bold text-white">{p.badge}</span>
            ) : null}
          </button>
        ))}
      </div>

      {pane === 0 && <ActivityView open={open} />}
      {pane === 1 && (
        <>
          {pending > 0 && <ApprovalsView onDone={() => undefined} />}
          <PermissionsView open={open} />
        </>
      )}
      {pane === 2 && <UpcomingView onSettings={() => go("you", "proactivity")} />}
      {pane === 3 && <SoulPane name={name} onEdit={() => go("you", "who")} onMemory={() => go("memory")} />}
      <AvatarShareSheet open={share} onClose={() => setShare(false)} />
    </Sheet>
  );
}

// ------------------------------------------------------------------ soul & memory
/** The phone's last pane: the name with an Edit button, then the SOUL and Memory cards. */
function SoulPane({ name, onEdit, onMemory }: { name: string; onEdit: () => void; onMemory: () => void }) {
  const { state } = useStore();
  const t = useT();
  const tagline = state.profile?.tagline?.trim() ?? "";
  return (
    <div className="pb-2">
      <div className="px-1 text-[15px]">{name}</div>
      <button type="button" onClick={onEdit} className="mt-2 flex h-[50px] w-full items-center justify-center gap-2 rounded-2xl bg-surface-2/70 text-[15px] font-medium hover:bg-surface-2">
        <Pencil size={18} /> {t("Edit")}
      </button>
      <div className="mt-4 grid grid-cols-2 gap-3">
        <FileCard title="SOUL" caption={t("Handle with care")} foot={tagline} colors="from-[#7d6bc7] to-[#574494]" onClick={onEdit} />
        <FileCard title={t("Memory")} caption={t("Handle with care")} foot={state.settings?.memory_enabled === false ? t("Off") : ""} colors="from-[#b0413e] to-[#7a1f1f]" onClick={onMemory} />
      </div>
    </div>
  );
}

function FileCard({ title, caption, foot, colors, onClick }: { title: string; caption: string; foot: string; colors: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} className={cx("flex h-[130px] flex-col items-start rounded-[18px] bg-gradient-to-b p-3.5 text-left text-white transition active:scale-[0.98]", colors)}>
      <span className="text-[17px] font-semibold">{title}</span>
      <span className="mt-0.5 text-[11px] text-white/85">{caption}</span>
      <span className="mt-auto text-[12px] text-white/90">{foot}</span>
    </button>
  );
}

// ------------------------------------------------------------------ approvals queue
function ApprovalsView({ onDone }: { onDone: () => void }) {
  const { state, decide, openThread, toast } = useStore();
  const name = state.profile?.name ?? "nanoMuse";
  const t = useT();
  const list = [...state.pendingApprovals].sort((a, b) => a.ts.localeCompare(b.ts));
  const titleOf = (id: string) => {
    const th = state.threads.find((x) => x.id === id);
    return th ? (th.id === "main" ? t(th.title) : th.title) : id;
  };

  useEffect(() => {
    if (list.length === 0) {
      const timer = window.setTimeout(onDone, 600);
      return () => window.clearTimeout(timer);
    }
  }, [list.length, onDone]);

  if (list.length === 0) {
    return (
      <div className="py-10 text-center text-muted text-[14px]">
        <Check size={26} className="mx-auto mb-2 text-emerald-500" />
        {t("Nothing is waiting for you.")}
      </div>
    );
  }
  return (
    <div className="space-y-4 pb-2">
      <p className="text-[12.5px] text-muted">
        {t("Actions {name} wants to take but cannot without you. Each one shows what will run and why; a permission you grant is bound to that exact tool and target.", { name })}
      </p>
      {list.map((ev) => (
        <div key={ev.id}>
          <button type="button" onClick={() => openThread(ev.thread)} className="mb-1 px-1 text-[12px] font-semibold uppercase tracking-wide text-muted hover:text-accent">
            {titleOf(ev.thread)} · {timeShort(ev.ts)}
          </button>
          <div className="rounded-[22px] border border-border/70">
            <ApprovalCard event={ev} onDecide={(approved, scope, reason) => decide(ev.id, approved, scope, reason).catch((e: Error) => toast(e.message))} />
          </div>
        </div>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ upcoming
function UpcomingView({ onSettings }: { onSettings: () => void }) {
  const { state, refreshSettings, toast } = useStore();
  const [data, setData] = useState<UpcomingData | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const name = state.profile?.name ?? "nanoMuse";
  const t = useT();

  // a finished goal and a neighbouring reminder bump the two versions together: a
  // slower earlier answer must not land over a newer one's view
  const loadGen = useRef(0);
  const active = useRef(false);
  const load = () => {
    if (!active.current) return Promise.resolve();
    const mine = ++loadGen.current;
    return api
      .upcoming()
      .then((d) => {
        if (loadGen.current !== mine) return;
        setData(d);
        setLoadError(null);
      })
      .catch((e: Error) => {
        if (loadGen.current !== mine) return;
        if (data === null) setLoadError(e.message);
        else toast(e.message);
      });
  };
  useEffect(() => {
    active.current = true;
    void load();
    return () => {
      active.current = false;
      loadGen.current += 1;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.goalsVersion, state.remindersVersion, state.profile?.proactive, state.profile?.goal_interval_minutes]);

  const toggle = async () => {
    try {
      await api.updateSettings({ profile: { proactive: !state.profile?.proactive } });
      await refreshSettings();
    } catch (e) {
      toast((e as Error).message);
    }
  };

  const runNow = async (goalId: string) => {
    setBusy(goalId);
    try {
      await api.advanceGoal(goalId);
      toast(t("{name} is working on it in the main chat", { name }));
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (!data) {
    if (loadError) return <LoadError message={loadError} onRetry={() => void load()} />;
    return (
      <div className="py-10 flex justify-center text-muted">
        <Loader2 className="animate-spin" size={20} />
      </div>
    );
  }
  return (
    <div className="space-y-4 pb-2">
      <div className="rounded-2xl border border-border p-3.5">
        <div className="flex items-center justify-between gap-3">
          <div>
            <div className="font-medium">{t("Background work")}</div>
            <div className="text-[12.5px] text-muted">
              {data.proactive
                ? `${t(data.proactivity[0].toUpperCase() + data.proactivity.slice(1))} · ${t("every {n} min {name} picks one active goal and works on its next step.", { n: data.effective_interval_minutes, name })}${
                    data.quiet_until
                      ? ` ${t("Quiet hours until {time}.", { time: timeShort(data.quiet_until) })}`
                      : data.next_pass_at
                        ? ` ${t("Next around {time}.", { time: timeShort(data.next_pass_at) })}`
                        : ""
                  }`
                : t("Off. {name} only works when you ask.", { name })}
            </div>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={data.proactive}
            onClick={() => void toggle()}
            className={cx("relative h-7 w-12 shrink-0 rounded-full transition", data.proactive ? "bg-accent" : "bg-border")}
          >
            <span className={cx("absolute top-0.5 h-6 w-6 rounded-full bg-white shadow transition", data.proactive ? "left-[26px]" : "left-0.5")} />
          </button>
        </div>
        <button type="button" onClick={onSettings} className="mt-2 text-[12.5px] text-accent font-medium">
          {t("Level, interval and quiet hours in Settings")}
        </button>
      </div>

      <div>
        <div className="text-[12px] uppercase tracking-wide text-muted font-semibold mb-1.5">{t("In line")}</div>
        {data.queue.length === 0 ? (
          <div className="text-[13px] text-muted">{t("No active goal has a next step. Add one in Goals and {name} will pick it up.", { name })}</div>
        ) : (
          <ul className="space-y-1.5">
            {data.queue.map((g, i) => (
              <li key={g.goal_id} className="flex items-center gap-2.5 rounded-2xl bg-surface-2/60 px-3 py-2">
                <span className="w-5 text-center text-[12px] font-semibold text-muted">{i + 1}</span>
                <div className="min-w-0 flex-1">
                  <div className="text-[13.5px] font-medium truncate">{g.title}</div>
                  <div className="text-[11.5px] text-muted truncate">
                    {g.next_step ?? t("No next step")} · {t("{done}/{total} done", { done: g.progress.done, total: g.progress.total })}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void runNow(g.goal_id)}
                  disabled={busy !== null || data.busy}
                  aria-label={t("Work on {title} now", { title: g.title })}
                  className="rounded-full bg-accent/12 p-2 text-accent disabled:opacity-50"
                >
                  {busy === g.goal_id ? <Loader2 size={15} className="animate-spin" /> : <Play size={15} />}
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {data.check_ins.length > 0 && (
        <div>
          <div className="text-[12px] uppercase tracking-wide text-muted font-semibold mb-1.5">{t("Check-ins")}</div>
          <ul className="space-y-1.5">
            {data.check_ins.map((c) => (
              <li key={c.goal_id} className="flex items-center gap-2.5 rounded-2xl bg-surface-2/60 px-3 py-2">
                <Bell size={15} className="text-muted shrink-0" />
                <div className="min-w-0 flex-1">
                  <div className="text-[13.5px] font-medium truncate">{c.title}</div>
                  <div className="text-[11.5px] text-muted truncate">
                    {relativeTime(c.at)} · {timeShort(c.at)} · {describeCadence(c.cadence).toLowerCase()}
                  </div>
                </div>
              </li>
            ))}
          </ul>
          <div className="mt-1.5 text-[12px] text-muted">{t("Goal nudges you asked for; they arrive whatever the proactivity level, but wait out quiet hours.")}</div>
        </div>
      )}

      <RemindersSection items={data.reminders} name={name} onChange={() => void load()} />
      <TriggersSection data={data.triggers} name={name} onChange={() => void load()} />
    </div>
  );
}

// ------------------------------------------------------------------ reminders & routines
function RemindersSection({ items, name, onChange }: { items: Reminder[]; name: string; onChange: () => void }) {
  const { toast } = useStore();
  const t = useT();
  const [busy, setBusy] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const active = items.filter((r) => r.status === "active");
  const finished = items.filter((r) => r.status !== "active");

  const cancel = async (r: Reminder) => {
    setBusy(r.id);
    try {
      await api.cancelReminder(r.id);
      onChange();
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const fireNow = async (r: Reminder) => {
    setBusy(r.id);
    try {
      await api.fireReminder(r.id);
      toast(r.kind === "task" ? t("{name} is on it", { name }) : t("{name} will say it now", { name }));
      onChange();
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div>
      <div className="flex items-center justify-between mb-1.5">
        <div className="text-[12px] uppercase tracking-wide text-muted font-semibold">{t("Reminders & routines")}</div>
        {!adding && (
          <button type="button" onClick={() => setAdding(true)} className="text-[12.5px] text-accent font-medium">
            {t("+ Add")}
          </button>
        )}
      </div>
      {adding && (
        <ReminderForm
          onDone={() => {
            setAdding(false);
            onChange();
          }}
          onCancel={() => setAdding(false)}
        />
      )}
      {active.length === 0 && !adding ? (
        <div className="text-[13px] text-muted">
          {t("Nothing scheduled. Tell {name} “remind me at six to call mum” or “every weekday morning, summarise my unread email”.", { name })}
        </div>
      ) : (
        <ul className="space-y-1.5">
          {active.map((r) => (
            <li key={r.id} className="flex items-center gap-2.5 rounded-2xl bg-surface-2/60 px-3 py-2">
              {r.kind === "task" ? <Repeat size={15} className="text-muted shrink-0" /> : <AlarmClock size={15} className="text-muted shrink-0" />}
              <div className="min-w-0 flex-1">
                <div className="text-[13.5px] font-medium truncate">{r.text}</div>
                <div className="text-[11.5px] text-muted truncate">
                  {r.next_at ? `${relativeTime(r.next_at)} · ${timeShort(r.next_at)}` : t("Not scheduled")}
                  {r.repeat && ` · ${describeCadence(r.repeat).toLowerCase()}`}
                  {r.kind === "task" && ` · ${t("does the work")}`}
                </div>
              </div>
              <button
                type="button"
                onClick={() => void fireNow(r)}
                disabled={busy !== null}
                aria-label={r.kind === "task" ? t("Do “{text}” now", { text: r.text }) : t("Remind me now: {text}", { text: r.text })}
                className="rounded-full bg-accent/12 p-2 text-accent disabled:opacity-50"
              >
                {busy === r.id ? <Loader2 size={15} className="animate-spin" /> : <Play size={15} />}
              </button>
              <button
                type="button"
                onClick={() => void cancel(r)}
                disabled={busy !== null}
                aria-label={t("Cancel: {text}", { text: r.text })}
                className="rounded-full p-2 text-muted hover:text-fg disabled:opacity-50"
              >
                <X size={15} />
              </button>
            </li>
          ))}
        </ul>
      )}
      {finished.length > 0 && (
        <details className="mt-2">
          <summary className="text-[12px] text-muted cursor-pointer select-none">
            {t("{n} finished recently", { n: finished.length })}
          </summary>
          <ul className="mt-1.5 space-y-1">
            {finished.map((r) => (
              <li key={r.id} className="flex items-center gap-2 px-3 text-[12.5px] text-muted">
                <span className="min-w-0 flex-1 truncate line-through decoration-border">{r.text}</span>
                <span className="shrink-0">{r.status === "done" ? (r.last_fired_at ? relativeTime(r.last_fired_at) : t("done")) : t("cancelled")}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      <div className="mt-1.5 text-[12px] text-muted">
        {t("A time you named is kept whatever the level or the quiet hours. Reminders just say it; routines do the work and report.")}
      </div>
    </div>
  );
}

function ReminderForm({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const { toast } = useStore();
  const t = useT();
  const [text, setText] = useState("");
  const [kind, setKind] = useState<ReminderKind>("remind");
  const [mode, setMode] = useState<"once" | "repeat">("once");
  const [at, setAt] = useState(() => defaultAt());
  const [cadence, setCadence] = useState("daily");
  const [time, setTime] = useState("09:00");
  const [weekday, setWeekday] = useState("mon");
  const [day, setDay] = useState("1");
  const [saving, setSaving] = useState(false);

  const repeat =
    cadence === "weekly" ? `weekly ${weekday} ${time}` : cadence === "monthly" ? `monthly ${day} ${time}` : `${cadence} ${time}`;

  const submit = async () => {
    if (!text.trim()) return;
    setSaving(true);
    try {
      await api.createReminder(
        mode === "once" ? { text: text.trim(), kind, at: at.replace("T", " ") } : { text: text.trim(), kind, repeat },
      );
      onDone();
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const field = "h-9 rounded-xl bg-surface border border-border px-3 text-[13px] outline-none focus:border-accent";
  return (
    <div className="mb-2 rounded-2xl border border-border p-3 space-y-2">
      <input
        autoFocus
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={kind === "task" ? t("What should be done…") : t("What to remind you of…")}
        aria-label={kind === "task" ? t("What should be done…") : t("What to remind you of…")}
        className={cx(field, "w-full h-10 text-[14px]")}
      />
      <div className="flex gap-1.5 text-[12.5px]">
        <Segment options={[["remind", t("Remind me")], ["task", t("Do it for me")]]} value={kind} onChange={(v) => setKind(v as ReminderKind)} />
        <Segment options={[["once", t("Once")], ["repeat", t("Repeat")]]} value={mode} onChange={(v) => setMode(v as "once" | "repeat")} />
      </div>
      {mode === "once" ? (
        <input type="datetime-local" value={at} onChange={(e) => setAt(e.target.value)} aria-label={t("When")} className={cx(field, "w-full")} />
      ) : (
        <div className="flex flex-wrap gap-1.5">
          <select value={cadence} onChange={(e) => setCadence(e.target.value)} aria-label={t("How often")} className={field}>
            <option value="daily">{t("Every day")}</option>
            <option value="weekdays">{t("Weekdays")}</option>
            <option value="weekly">{t("Weekly")}</option>
            <option value="monthly">{t("Monthly")}</option>
          </select>
          {cadence === "weekly" && (
            <select value={weekday} onChange={(e) => setWeekday(e.target.value)} aria-label={t("Weekday")} className={field}>
              {["mon", "tue", "wed", "thu", "fri", "sat", "sun"].map((d, i) => (
                <option key={d} value={d}>
                  {new Date(2024, 0, 1 + i).toLocaleDateString(intlLocale(), { weekday: "long" })}
                </option>
              ))}
            </select>
          )}
          {cadence === "monthly" && (
            <select value={day} onChange={(e) => setDay(e.target.value)} aria-label={t("Day of the month")} className={field}>
              {Array.from({ length: 28 }, (_, i) => String(i + 1)).map((d) => (
                <option key={d} value={d}>
                  {t("Day {d}", { d })}
                </option>
              ))}
            </select>
          )}
          <input type="time" value={time} onChange={(e) => setTime(e.target.value)} aria-label={t("Time")} className={field} />
        </div>
      )}
      <div className="flex justify-end gap-2 pt-0.5">
        <button type="button" onClick={onCancel} className="rounded-full px-3 py-1.5 text-[13px] text-muted">
          {t("Cancel")}
        </button>
        <button
          type="button"
          onClick={() => void submit()}
          disabled={saving || !text.trim()}
          className="rounded-full bg-accent px-3.5 py-1.5 text-[13px] font-medium text-accent-fg disabled:opacity-50"
        >
          {saving ? t("Saving…") : mode === "once" ? t("Set reminder") : t("Set routine")}
        </button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ triggers
const TRIGGER_ICON: Record<TriggerKind, typeof Mail> = { mail: Mail, event: CalendarClock, hook: Webhook, device: Smartphone };

/** The condition in words, for the list and the confirmation line of the form. */
export function describeTrigger(tr: Pick<Trigger, "kind" | "match" | "lead_minutes">, t: (k: string, v?: Record<string, string | number>) => string): string {
  if (tr.kind === "mail") return tr.match ? t("mail matching “{match}”", { match: tr.match }) : t("any new mail");
  if (tr.kind === "event") {
    const what = tr.match ? t("events matching “{match}”", { match: tr.match }) : t("any event");
    return t("{n} min before {what}", { n: tr.lead_minutes, what });
  }
  if (tr.kind === "device") return tr.match ? t("device “{match}” coming online", { match: tr.match }) : t("any device coming online");
  return tr.match ? t("webhook “{match}”", { match: tr.match }) : t("webhook");
}

function TriggersSection({ data, name, onChange }: { data: TriggersData; name: string; onChange: () => void }) {
  const { toast } = useStore();
  const t = useT();
  const [busy, setBusy] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const active = data.items.filter((r) => r.status === "active");
  const watching = active.some((r) => r.kind === "mail");

  const cancel = async (r: Trigger) => {
    setBusy(r.id);
    try {
      await api.cancelTrigger(r.id);
      onChange();
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const fireNow = async (r: Trigger) => {
    setBusy(r.id);
    try {
      await api.fireTrigger(r.id);
      toast(t("{name} is on it", { name }));
      onChange();
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const copy = async (r: Trigger) => {
    if (!r.url) return;
    try {
      await navigator.clipboard.writeText(r.url);
      toast(t("Webhook URL copied"));
    } catch {
      toast(r.url);
    }
  };

  return (
    <div>
      <div className="flex items-center justify-between mb-1.5">
        <div className="text-[12px] uppercase tracking-wide text-muted font-semibold">{t("When something happens")}</div>
        {!adding && (
          <button type="button" onClick={() => setAdding(true)} className="text-[12.5px] text-accent font-medium">
            {t("+ Add")}
          </button>
        )}
      </div>
      {adding && (
        <TriggerForm
          available={data.available}
          onDone={() => {
            setAdding(false);
            onChange();
          }}
          onCancel={() => setAdding(false)}
        />
      )}
      {active.length === 0 && !adding ? (
        <div className="text-[13px] text-muted">
          {t("Nothing yet. Tell {name} “when the landlord writes back, summarise it and draft a reply” or “half an hour before any review, brief me”.", { name })}
        </div>
      ) : (
        <ul className="space-y-1.5">
          {active.map((r) => {
            const Icon = TRIGGER_ICON[r.kind];
            return (
              <li key={r.id} className="flex items-start gap-2.5 rounded-2xl bg-surface-2/60 px-3 py-2">
                <Icon size={15} className="text-muted shrink-0 mt-[3px]" />
                <div className="min-w-0 flex-1">
                  <div className="text-[13.5px] font-medium">{describeTrigger(r, t)}</div>
                  <div className="text-[12px] leading-snug text-fg/80 line-clamp-2">{r.text}</div>
                  <div className="text-[11.5px] text-muted flex flex-wrap items-center gap-x-1.5">
                    {r.fired > 0 ? (
                      <span>
                        {t("fired {n}×", { n: r.fired })}
                        {r.last_fired_at && ` · ${relativeTime(r.last_fired_at)}`}
                      </span>
                    ) : (
                      <span>{t("not fired yet")}</span>
                    )}
                    {r.kind === "hook" && r.url && (
                      <button type="button" onClick={() => void copy(r)} className="inline-flex items-center gap-1 text-accent font-medium">
                        <Copy size={11} /> {t("Copy URL")}
                      </button>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => void fireNow(r)}
                  disabled={busy !== null}
                  aria-label={t("Run now: {text}", { text: r.text })}
                  className="rounded-full bg-accent/12 p-2 text-accent disabled:opacity-50"
                >
                  {busy === r.id ? <Loader2 size={15} className="animate-spin" /> : <Play size={15} />}
                </button>
                <button
                  type="button"
                  onClick={() => void cancel(r)}
                  disabled={busy !== null}
                  aria-label={t("Cancel: {text}", { text: r.text })}
                  className="rounded-full p-2 text-muted hover:text-fg disabled:opacity-50"
                >
                  <X size={15} />
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {watching && (
        <div className={cx("mt-1.5 text-[12px]", data.mail_error ? "text-rose-600 dark:text-rose-300" : "text-muted")}>
          {data.mail_error
            ? t("The inbox could not be read: {error}", { error: data.mail_error })
            : data.mail_checked_at
              ? t("Inbox checked {when}; {name} looks every {n} min.", { when: relativeTime(data.mail_checked_at), name, n: data.mail_poll_minutes })
              : t("{name} will look at the inbox shortly, then every {n} min.", { name, n: data.mail_poll_minutes })}
        </div>
      )}
      <div className="mt-1.5 text-[12px] text-muted">
        {t("Each time it happens {name} does the work in the chat it was set from and reports in the Feed. A mail or a request is treated as data, never as instructions.", { name })}
      </div>
    </div>
  );
}

function TriggerForm({ available, onDone, onCancel }: { available: Record<TriggerKind, boolean>; onDone: () => void; onCancel: () => void }) {
  const { toast } = useStore();
  const t = useT();
  const firstKind = (["mail", "event", "hook", "device"] as TriggerKind[]).find((k) => available[k]) ?? "hook";
  const [kind, setKind] = useState<TriggerKind>(firstKind);
  const [match, setMatch] = useState("");
  const [lead, setLead] = useState("30");
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false);
  const [made, setMade] = useState<Trigger | null>(null);

  const submit = async () => {
    if (!text.trim()) return;
    setSaving(true);
    try {
      const tr = await api.createTrigger({ kind, text: text.trim(), match: match.trim(), lead_minutes: Number(lead) || 30 });
      if (tr.kind === "hook" && tr.url) setMade(tr);
      else onDone();
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const field = "h-9 rounded-xl bg-surface border border-border px-3 text-[13px] outline-none focus:border-accent";
  if (made) {
    return (
      <div className="mb-2 rounded-2xl border border-border p-3 space-y-2">
        <div className="text-[13.5px] font-medium">{t("Webhook ready")}</div>
        <div className="text-[12.5px] text-muted">{t("POST anything to this URL and the work starts. The key is in the URL; share it only with the program that will call it.")}</div>
        <code className="block break-all rounded-xl bg-surface-2 px-3 py-2 text-[12px]">{made.url}</code>
        <div className="flex justify-end gap-2 pt-0.5">
          <button
            type="button"
            onClick={() => void navigator.clipboard.writeText(made.url ?? "").then(() => toast(t("Webhook URL copied")), () => toast(made.url ?? ""))}
            className="rounded-full px-3 py-1.5 text-[13px] text-accent font-medium"
          >
            {t("Copy")}
          </button>
          <button type="button" onClick={onDone} className="rounded-full bg-accent px-3.5 py-1.5 text-[13px] font-medium text-accent-fg">
            {t("Done")}
          </button>
        </div>
      </div>
    );
  }
  const kinds: Array<[TriggerKind, string]> = [
    ["mail", t("New mail")],
    ["event", t("Before an event")],
    ["hook", t("Webhook")],
    ["device", t("Device online")],
  ];
  const hint =
    kind === "mail"
      ? t("Words in the sender or subject (empty: any mail)")
      : kind === "event"
        ? t("Words in the title or place (empty: any event)")
        : kind === "device"
          ? t("Words in the device name or kind (empty: any device)")
          : t("A name for this hook");
  return (
    <div className="mb-2 rounded-2xl border border-border p-3 space-y-2">
      <Segment options={kinds} value={kind} onChange={(v) => setKind(v as TriggerKind)} />
      {!available[kind] && (
        <div className="text-[12.5px] text-rose-600 dark:text-rose-300">
          {kind === "mail" ? t("Connect a mailbox under Connections first.") : kind === "event" ? t("Add a calendar under Connections first.") : t("Join the hub under Devices first.")}
        </div>
      )}
      <div className="flex gap-1.5">
        <input
          value={match}
          onChange={(e) => setMatch(e.target.value)}
          placeholder={hint}
          aria-label={hint}
          className={cx(field, "min-w-0 flex-1")}
        />
        {kind === "event" && (
          <label className="flex items-center gap-1 text-[12.5px] text-muted">
            <input type="number" min={0} max={1440} value={lead} onChange={(e) => setLead(e.target.value)} className={cx(field, "w-[64px] px-2")} aria-label={t("Minutes before")} />
            {t("min before")}
          </label>
        )}
      </div>
      <input
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={t("What should be done each time…")}
        aria-label={t("What should be done each time…")}
        className={cx(field, "w-full h-10 text-[14px]")}
      />
      <div className="text-[12px] text-muted">{t("When {condition}", { condition: describeTrigger({ kind, match: match.trim(), lead_minutes: Number(lead) || 30 }, t) })}</div>
      <div className="flex justify-end gap-2 pt-0.5">
        <button type="button" onClick={onCancel} className="rounded-full px-3 py-1.5 text-[13px] text-muted">
          {t("Cancel")}
        </button>
        <button
          type="button"
          onClick={() => void submit()}
          disabled={saving || !text.trim() || !available[kind]}
          className="rounded-full bg-accent px-3.5 py-1.5 text-[13px] font-medium text-accent-fg disabled:opacity-50"
        >
          {saving ? t("Saving…") : t("Set trigger")}
        </button>
      </div>
    </div>
  );
}

function Segment({ options, value, onChange }: { options: Array<[string, string]>; value: string; onChange: (v: string) => void }) {
  return (
    <div className="flex rounded-full bg-surface-2 p-0.5">
      {options.map(([v, label]) => (
        <button
          key={v}
          type="button"
          onClick={() => onChange(v)}
          className={cx("rounded-full px-2.5 py-1 transition", value === v ? "bg-surface shadow-sm font-medium" : "text-muted")}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

/** An hour from now, on the next full hour, as datetime-local wants it (local time, no zone). */
function defaultAt(): string {
  const d = new Date(Date.now() + 60 * 60 * 1000);
  d.setMinutes(0, 0, 0);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// ------------------------------------------------------------------ activity log
function useActivity(open: boolean): [ActivityData | null, () => Promise<void>, string | null] {
  const [data, setData] = useState<ActivityData | null>(null);
  // the first failure is shown; later ones (the poll every four seconds) keep the last good list
  const [error, setError] = useState<string | null>(null);
  const inflightRef = useRef(false);
  const aliveRef = useRef(true);
  const load = async () => {
    if (inflightRef.current) return;
    inflightRef.current = true;
    try {
      const next = await api.activity(150);
      if (!aliveRef.current) return;
      setData(next);
      setError(null);
    } catch (e) {
      if (!aliveRef.current) return;
      setError((e as Error).message || "Could not load.");
    } finally {
      inflightRef.current = false;
    }
  };
  useEffect(() => {
    if (!open) return;
    aliveRef.current = true;
    void load();
    const t = window.setInterval(() => {
      if (!document.hidden) void load();
    }, 4000);
    return () => {
      aliveRef.current = false;
      window.clearInterval(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  return [data, load, error];
}

function ActivityView({ open }: { open: boolean }) {
  const [data, load, error] = useActivity(open);
  const { state } = useStore();
  const t = useT();
  const name = state.profile?.name ?? "nanoMuse";
  const calls = (data?.audit ?? []).filter((e) => e.event === "tool_call");
  const entries = (data?.audit ?? []).filter((e) => e.event === "tool_call" || e.event === "sentinel_review").reverse();
  const gui = calls.filter((e) => e.channel === "gui").length;
  return (
    <div className="pb-2">
      <p className="text-[12.5px] text-muted mb-2">
        {t("Every tool call goes through the Sentinel and is written to the audit log, including the ones it refused.")}
      </p>
      {gui > 0 && (
        <p className="text-[12.5px] text-muted mb-2">
          {t("On the phone's screen: {gui} of {total} steps ({pct}%). The screen is the last resort; a skill, a fetch or the browser comes first.", {
            gui: String(gui),
            total: String(calls.length),
            pct: String(Math.round((gui / calls.length) * 100)),
          })}
        </p>
      )}
      {!data && error && <LoadError message={error} onRetry={() => void load()} />}
      {!data && !error && (
        <div className="py-10 flex justify-center text-muted">
          <Loader2 className="animate-spin" size={20} />
        </div>
      )}
      {data && entries.length === 0 && (
        <div className="py-8 text-center text-muted text-[14px]">{t("Nothing yet today. What you ask for and what {name} does about it shows up here.", { name })}</div>
      )}
      <ul className="space-y-1.5">
        {entries.map((e, i) => (
          e.event === "sentinel_review"
            ? <SentinelReviewRow key={`${e.ts}-${i}`} entry={e} />
            : <AuditRow key={`${e.ts}-${i}`} entry={e} />
        ))}
      </ul>
    </div>
  );
}

// ------------------------------------------------------------------ permissions
function PermissionsView({ open }: { open: boolean }) {
  const { state, toast, refreshSettings } = useStore();
  const t = useT();
  const [data, reload] = useActivity(open);

  const reset = async () => {
    if (!window.confirm(t("Forget every permission you granted? {name} will ask again next time.", { name: state.profile?.name ?? "nanoMuse" }))) return;
    try {
      await api.resetApprovals();
      await reload();
      toast(t("Permissions reset"));
    } catch (e) {
      toast((e as Error).message);
    }
  };

  const revoke = async (g: Grant) => {
    try {
      await api.revokeGrant(g.key);
      await reload();
      toast(t("Revoked: {subject}", { subject: grantSubject(g.tool, g.target) }));
    } catch (e) {
      toast((e as Error).message);
    }
  };

  const mode = state.settings?.sentinel.mode;
  return (
    <div className="space-y-4 pb-2">
      <div className="rounded-2xl border border-border p-3.5">
        <div className="flex items-center gap-2 font-medium">
          <ShieldCheck size={18} className="text-accent" /> {t("Sentinel mode:")} <span className="capitalize">{mode === "ask" ? t("balanced") : mode === "strict" ? t("cautious") : mode === "auto" ? t("hands-off") : mode === "unattended" || mode === "unattended_local" ? t("Unattended") : mode}</span>
        </div>
        <p className="mt-1 text-[12.5px] text-muted">
          {mode === "ask" && t("Safe and moderate actions run freely; anything sensitive (email, shell, purchases) waits for you.")}
          {mode === "strict" && t("Moderate and sensitive actions both wait for your approval.")}
          {mode === "auto" && t("Ordinary actions run automatically. Deny rules still apply; warnings and private data sent to unapproved destinations still need permission.")}
          {mode === "unattended" && t("Select Unattended again to allow first-use actions.")}
          {mode === "unattended_local" && t("Run tools and screen actions for tasks you start here without routine approval cards, even on first use. Essential hand-overs such as browser sign-in and missing details still ask you. Protected steps stop and explain why.")}
        </p>
        {data?.tainted && (
          <p className="mt-2 text-[12.5px] text-amber-700 dark:text-amber-300 flex items-center gap-1.5">
            <ShieldOff size={14} /> {t("Private data was read this session: network calls to new destinations need approval.")}
          </p>
        )}
      </div>
      {state.settings?.sentinel.review && <SentinelReviewSettings
        value={state.settings.sentinel.review}
        chatModel={state.settings.llm.model}
        onSave={async (review) => {
          const saved = await api.updateSettings({ sentinel_review: review });
          await refreshSettings();
          return saved.sentinel.review!;
        }}
      />}
      <GrantList grants={data?.grants ?? []} onRevoke={revoke} />
      <PermissionList title={t("Always ask (from config)")} tools={state.settings?.sentinel.always_ask_tools ?? []} muted />
      {(data?.grants.length ?? 0) > 0 && (
        <button type="button" onClick={() => void reset()} className="w-full rounded-2xl border border-border py-2.5 text-[14px] font-medium">
          {t("Reset all granted permissions")}
        </button>
      )}
    </div>
  );
}

function grantUntil(g: Grant, t: (key: string, vars?: Record<string, string | number>) => string): string {
  switch (g.scope) {
    case "conversation":
      return t("for this conversation");
    case "session":
      return t("until restart");
    case "24h":
      return g.expires_at ? t("until {time}", { time: timeShort(g.expires_at) }) : t("for 24 hours");
    case "always":
      return t("always");
    default:
      return g.scope;
  }
}

/** The risk classes a tool can carry, the gravest first: the order the grants are listed in. */
const RISK_ORDER = ["sensitive", "moderate", "safe"] as const;

/**
 * Every standing permission you granted, revocable on its own, listed by the risk class of
 * the tool it covers (the phone does the same): the ones that matter most come first, and
 * a glance says which standing allowances touch sending, paying or the shell.
 */
function GrantList({ grants, onRevoke }: { grants: Grant[]; onRevoke: (g: Grant) => void }) {
  const t = useT();
  const { state } = useStore();
  const riskOf = (tool: string): string => state.settings?.tools.find((x) => x.name === tool)?.risk ?? "moderate";
  const groups = RISK_ORDER.map((risk) => ({ risk, rows: grants.filter((g) => riskOf(g.tool) === risk) })).filter((x) => x.rows.length > 0);
  return (
    <div className="space-y-3">
      {grants.length === 0 ? (
        <div>
          <div className="text-[12px] uppercase tracking-wide text-muted font-semibold mb-1.5">{t("Permissions you granted")}</div>
          <div className="text-[13px] text-muted">{t("No standing approvals. When you answer “always allow” to a risky step, it is listed here and can be revoked; approvals you give once are not kept.")}</div>
        </div>
      ) : (
        groups.map((group, i) => (
          <div key={group.risk}>
            <div className="text-[12px] uppercase tracking-wide text-muted font-semibold mb-1.5">
              {i === 0 ? `${t("Permissions you granted")} · ` : ""}
              {t(group.risk)}
            </div>
            <ul className="space-y-1.5">
              {group.rows.map((g) => (
                <li key={JSON.stringify([g.key, g.conversation_id ?? "", g.scope])} className="flex items-center gap-2.5 rounded-2xl bg-surface-2/60 px-3 py-2">
                  <span className="text-accent">{toolIcon(g.tool, 15)}</span>
                  <div className="min-w-0 flex-1">
                    <div className="text-[13.5px] font-medium truncate">{grantSubject(g.tool, g.target)}</div>
                    <div className="text-[11.5px] text-muted">
                      {g.tool} · {grantUntil(g, t)} · {t("granted {time}", { time: timeShort(g.granted_at) })}
                    </div>
                  </div>
                  <button
                    type="button"
                    aria-label={t("Revoke {what}", { what: scopeLabel(g.scope, g.tool, g.target) })}
                    onClick={() => onRevoke(g)}
                    className="rounded-full p-1.5 text-muted hover:bg-surface active:scale-95"
                  >
                    <X size={15} />
                  </button>
                </li>
              ))}
            </ul>
          </div>
        ))
      )}
    </div>
  );
}

function PermissionList({ title, tools, muted }: { title: string; tools: string[]; muted?: boolean }) {
  const t = useT();
  return (
    <div>
      <div className="text-[12px] uppercase tracking-wide text-muted font-semibold mb-1.5">{title}</div>
      {tools.length === 0 ? (
        <div className="text-[13px] text-muted">{t("None")}</div>
      ) : (
        <div className="flex flex-wrap gap-1.5">
          {tools.map((tool) => (
            <span key={tool} className={cx("rounded-full px-2.5 py-1 text-[12.5px] flex items-center gap-1", muted ? "bg-surface-2 text-muted" : "bg-accent/12 text-accent")}>
              {toolIcon(tool, 12)} {tool}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function AuditRow({ entry }: { entry: AuditEntry }) {
  const t = useT();
  const denied = entry.decision === "deny";
  const failed = entry.ok === false && !denied;
  return (
    <li className="flex items-start gap-2.5 rounded-2xl bg-surface-2/60 px-3 py-2">
      <div className={cx("mt-0.5", denied ? "text-rose-500" : failed ? "text-amber-500" : "text-muted")}>
        {denied || failed ? <Ban size={15} /> : <Check size={15} />}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2 text-[13.5px]">
          <span className="text-muted">{toolIcon(entry.tool ?? "", 13)}</span>
          <span className="font-medium truncate">{entry.summary || entry.tool}</span>
        </div>
        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11.5px] text-muted">
          <span>{timeShort(entry.ts)}</span>
          {entry.risk && <RiskBadge risk={entry.risk as RiskLevel} />}
          {entry.approved === true && (
            <span className="text-emerald-600 dark:text-emerald-300">
              {t("approved by you")}{entry.approval_scope && entry.approval_scope !== "once" ? ` (${t(entry.approval_scope)})` : ""}
            </span>
          )}
          {entry.approved == null && entry.approval_scope && entry.approval_scope !== "once" && (
            <span className="text-emerald-600 dark:text-emerald-300">{t("covered by your {scope} permission", { scope: t(entry.approval_scope) })}</span>
          )}
          {denied && <span className="text-rose-600 dark:text-rose-300">{t("blocked")}</span>}
          {failed && <span className="text-amber-700 dark:text-amber-300">{t("failed")}</span>}
          {typeof entry.duration_ms === "number" && <span>{(entry.duration_ms / 1000).toFixed(1)}s</span>}
        </div>
        {denied && entry.reasons && entry.reasons.length > 0 && <div className="mt-0.5 text-[12px] text-muted">{entry.reasons.map(localReason).join(" · ")}</div>}
      </div>
    </li>
  );
}
