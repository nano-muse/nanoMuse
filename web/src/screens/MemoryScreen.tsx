import { Brain, Loader2, Plus, Sparkles, Trash2, Undo2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { PageBar } from "../components/BackBar";
import { LoadError } from "../components/LoadError";
import { intlLocale, useT } from "../i18n";
import { useStore } from "../store";
import type { MemoryChange, MemoryItem, MemoryPage } from "../types";
import { relativeTime } from "../util";

const CATEGORIES = ["profile", "preference", "people", "routine", "constraint", "general"];

/** "Your Memory files, which you can read and edit directly." */
export function MemoryScreen() {
  const { state, toast, openThread, setTab } = useStore();
  // null until the first answer: the empty state must not flash while the list is on its way
  const [listing, setListing] = useState<MemoryPage | null>(null);
  const items = listing?.items ?? null;
  const total = listing?.total ?? 0;
  const nextCursor = listing?.next_cursor ?? null;
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [changes, setChanges] = useState<MemoryChange[]>([]);
  const [content, setContent] = useState("");
  const [category, setCategory] = useState("profile");
  const [adding, setAdding] = useState(false);
  const [tidying, setTidying] = useState(false);
  const name = state.profile?.name ?? "nanoMuse";
  const t = useT();

  // saves arrive together (one turn can store several memories): a slower earlier load
  // must not land over a newer one's answer
  const loadGen = useRef(0);
  const active = useRef(false);
  const load = () => {
    if (!active.current) return Promise.resolve();
    const mine = ++loadGen.current;
    setLoading(true);
    return Promise.all([api.memoryPage(), api.memoryChanges()])
      .then(([page, nextChanges]) => {
        if (loadGen.current !== mine) return;
        setListing(page);
        setChanges(nextChanges);
        setLoadError(null);
      })
      .catch((e: Error) => {
        if (loadGen.current !== mine) return;
        if (items === null) setLoadError(e.message);
        else toast(e.message);
      })
      .finally(() => {
        if (loadGen.current === mine) setLoading(false);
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
  }, [state.memoryVersion]);

  const loadMore = async () => {
    if (!nextCursor || loading || !items) return;
    const mine = ++loadGen.current;
    setLoading(true);
    try {
      const page = await api.memoryPage(nextCursor);
      if (loadGen.current !== mine) return;
      const seen = new Set(items.map((m) => m.id));
      const next = [...items, ...page.items.filter((m) => !seen.has(m.id))];
      // A change from another client can affect rows already displayed. A
      // cursor only gives us the older rows, so get a fresh list in that case.
      if (page.total !== total || (!page.next_cursor && next.length !== page.total)) {
        await load();
        return;
      }
      setListing({ ...page, items: next });
    } catch (e) {
      if (loadGen.current === mine) toast((e as Error).message);
    } finally {
      if (loadGen.current === mine) setLoading(false);
    }
  };

  const grouped = useMemo(() => {
    const map = new Map<string, MemoryItem[]>();
    for (const m of items ?? []) {
      const group = map.get(m.category);
      if (group) group.push(m);
      else map.set(m.category, [m]);
    }
    return [...map.entries()].sort((a, b) => b[1].length - a[1].length);
  }, [items]);

  const add = async () => {
    if (!content.trim()) return;
    setAdding(true);
    try {
      await api.addMemory(content.trim(), category);
      setContent("");
      await load();
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setAdding(false);
    }
  };

  const forget = async (m: MemoryItem) => {
    if (!window.confirm(t("Forget “{text}”?", { text: m.content.slice(0, 60) }))) return;
    try {
      await api.forgetMemory(m.id);
      setListing((previous) => {
        if (!previous?.items.some((item) => item.id === m.id)) return previous;
        return { ...previous, items: previous.items.filter((item) => item.id !== m.id), total: previous.total - 1 };
      });
      // Retire reads from before the deletion and refresh its undo entry as well.
      await load();
    } catch (e) {
      toast((e as Error).message);
    }
  };

  // One pass of the tidy-up the agent also runs on its own: merge lines that say the same
  // thing, drop what was never a fact. Every change lands in "Recent changes" with an undo.
  const tidy = async () => {
    setTidying(true);
    try {
      const report = await api.tidyMemory();
      toast(
        report.changed === 0
          ? t("Nothing to tidy: {n} memories, all distinct.", { n: report.considered })
          : t("Tidied: {merged} merged, {dropped} dropped. Undo below if needed.", {
              merged: report.merged.length,
              dropped: report.dropped.length,
            }),
      );
      await load();
    } catch (e) {
      toast((e as Error).message);
    } finally {
      setTidying(false);
    }
  };

  const restore = async (c: MemoryChange) => {
    try {
      await api.restoreMemoryChange(c.id);
      await load();
    } catch (e) {
      toast((e as Error).message);
    }
  };

  return (
    <div className="flex h-full flex-col">
      <PageBar
        title={t("Memory")}
        description={t("What {name} remembers about you. Read it, add to it, or make {name} forget; nothing here is hidden from you.", { name })}
        actions={
          (items?.length ?? 0) >= 2 && (
            <button
              type="button"
              disabled={tidying}
              onClick={() => void tidy()}
              title={t("Merge lines that say the same thing and drop what was never a fact about you. Every change can be undone.")}
              className="flex h-10 items-center gap-1.5 rounded-full bg-surface px-3.5 text-[13.5px] font-medium shadow-[0_1px_4px_rgba(0,0,0,0.14)] disabled:opacity-50 dark:border dark:border-border dark:shadow-none"
            >
              <Sparkles size={15} className={tidying ? "animate-pulse text-accent" : "text-accent"} />
              {tidying ? t("Tidying…") : t("Tidy up")}
            </button>
          )
        }
      />

      <div className="flex-1 overflow-y-auto px-4 pb-6 space-y-5">
        <div className="rounded-3xl bg-surface border border-border/70 shadow-sm p-3.5 space-y-2.5">
          <textarea
            value={content}
            onChange={(e) => setContent(e.target.value)}
            rows={2}
            placeholder={t("Tell {name} something to remember, e.g. “I'm vegetarian” or “My sister's birthday is 14 May”", { name })}
            aria-label={t("Tell {name} something to remember", { name })}
            className="w-full resize-none rounded-2xl bg-surface-2 px-3.5 py-2.5 text-[14.5px] outline-none focus:ring-2 focus:ring-accent/40"
          />
          <div className="flex items-center gap-2">
            <select
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              aria-label={t("Category")}
              className="rounded-2xl bg-surface-2 px-3 py-2 text-[13.5px] outline-none"
            >
              {CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {t(c)}
                </option>
              ))}
            </select>
            <div className="flex-1" />
            <button
              type="button"
              disabled={!content.trim() || adding}
              onClick={() => void add()}
              className="rounded-2xl bg-accent text-accent-fg px-3.5 py-2 text-[14px] font-medium flex items-center gap-1.5 disabled:opacity-50"
            >
              <Plus size={16} /> {t("Remember")}
            </button>
          </div>
        </div>

        {items === null && loadError && <LoadError message={loadError} onRetry={() => void load()} />}
        {items === null && !loadError && (
          <div className="flex justify-center py-10 text-muted">
            <Loader2 className="animate-spin" size={20} />
          </div>
        )}
        {items !== null && items.length === 0 && (
          <div className="rounded-3xl border border-dashed border-border p-6 text-center">
            <Brain className="mx-auto text-accent" />
            <div className="mt-2 font-semibold">{t("Nothing remembered yet")}</div>
            <p className="mt-1 text-[13.5px] text-muted">
              {t("{name} saves durable facts you share in chat (preferences, people, routines) and never secrets.", { name })}
            </p>
            <button
              type="button"
              onClick={() => {
                openThread("main");
                setTab("chat");
              }}
              className="mt-3 rounded-full bg-accent px-4 py-2 text-[13.5px] font-semibold text-accent-fg"
            >
              {t("Tell {name} something to remember", { name })}
            </button>
          </div>
        )}

        {grouped.map(([cat, list]) => (
          <section key={cat}>
            <div className="px-1 mb-2 text-[12px] font-semibold uppercase tracking-wide text-muted">
              {t(cat === "approval_feedback" ? "Approval notes" : cat)} · {list.length}
            </div>
            <ul className="rounded-3xl bg-surface border border-border/70 shadow-sm divide-y divide-border/70 overflow-hidden">
              {list.map((m) => (
                <li key={m.id} className="flex items-start gap-3 px-4 py-3">
                  <div className="flex-1 min-w-0">
                    <div className="text-[14.5px] leading-snug break-words">{m.content}</div>
                    <div className="mt-0.5 text-[11.5px] text-muted">
                      {m.source === "user" || m.category === "approval_feedback" ? t("added by you") : t("saved by {name}", { name })} · {relativeTime(m.created_at)}
                      {m.updated_at ? ` · ${t("updated {when}", { when: relativeTime(m.updated_at) })}` : ""}
                    </div>
                  </div>
                  <button type="button" aria-label={t("Forget")} onClick={() => void forget(m)} className="p-1.5 text-muted hover:text-rose-500">
                    <Trash2 size={17} />
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ))}

        {items && items.length > 0 && total > 0 && (
          <div className="flex flex-col items-center gap-2">
            <p role="status" className="text-[12px] text-muted">
              {t("Showing {shown} of {total} memories", {
                shown: items.length.toLocaleString(intlLocale()), total: total.toLocaleString(intlLocale()),
              })}
            </p>
            {nextCursor !== null && (
              <button
                type="button"
                data-testid="memory-load-more"
                disabled={loading}
                onClick={() => void loadMore()}
                className="flex items-center gap-1.5 rounded-full bg-surface-2 px-4 py-2 text-[13px] font-medium text-fg/80 disabled:opacity-50"
              >
                {loading
                  ? t("Loading…")
                  : t("Load more memories · {n} more", { n: (total - items.length).toLocaleString(intlLocale()) })}
              </button>
            )}
          </div>
        )}

        {changes.length > 0 && (
          <section>
            <div className="px-1 mb-2 text-[12px] font-semibold uppercase tracking-wide text-muted">{t("Recent changes")}</div>
            <ul className="rounded-3xl bg-surface border border-border/70 shadow-sm divide-y divide-border/70 overflow-hidden">
              {changes.map((c) => (
                <li key={c.id} className={`px-4 py-3 ${c.restored ? "opacity-60" : ""}`}>
                  <div className="flex items-start gap-3">
                    <div className="flex-1 min-w-0 text-[13.5px] leading-snug">
                      <div className="text-muted">
                        {c.action === "merge" ? t("Merged") : c.action === "drop" ? t("Dropped") : c.action === "forget" ? t("Forgot") : t("Updated")}
                        {c.reason ? ` · ${c.reason}` : ""} · {relativeTime(c.at)}
                        {c.restored ? ` · ${t("restored")}` : ""}
                      </div>
                      {c.before.map((m) => (
                        <div key={m.id} className="break-words line-through text-muted">
                          {m.content}
                        </div>
                      ))}
                      {c.after && <div className="break-words">→ {c.after.content}</div>}
                    </div>
                    {!c.restored && (
                      <button
                        type="button"
                        onClick={() => void restore(c)}
                        className="shrink-0 rounded-xl bg-surface-2 px-2.5 py-1.5 text-[12.5px] font-medium flex items-center gap-1"
                      >
                        <Undo2 size={14} /> {t("Undo")}
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </div>
  );
}
