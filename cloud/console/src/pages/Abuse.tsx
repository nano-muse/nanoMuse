/** Traffic that is not the apps, plus automated black-market defense controls (dry-run & live
 *  sweeps, dynamic disposable-domain blocklist, and recent automated actions). */

import { useState } from "react";
import type { PageProps } from "../App";
import { ApiError, post } from "../lib/api";
import { fmt, money, pct, when } from "../lib/format";
import { invalidate, useData } from "../lib/hooks";
import { nameOf, useT } from "../lib/i18n";
import type { Abuse as AbuseT, AbuseSweepResult, AutoAbuseView } from "../lib/types";
import { Ranks } from "../ui/charts";
import { Btn, DataTable, Grid, Kpi, Kpis, Note, Panel, Pill, useDialog, useToast } from "../ui/primitives";
import { Ago, IpChip, PlatformPill, Who } from "../ui/who";
import { Loaded } from "./common";

function AutoAbusePanel({ days }: { days: number }) {
  const T = useT();
  const toast = useToast();
  const dialog = useDialog();
  const autoQ = useData<AutoAbuseView>("/v1/admin/abuse/auto", { poll: 120_000 });
  const [busy, setBusy] = useState(false);
  const [domainInput, setDomainInput] = useState("");
  const [lastSweep, setLastSweep] = useState<AbuseSweepResult | null>(null);

  const runSweep = async (dryRun: boolean) => {
    const windowDays = Math.max(1, Math.min(days, 90));
    if (!dryRun) {
      const ok = await dialog({
        title: T.ab.autoSweepNow,
        body: T.ab.autoConfirmSweep(windowDays),
        danger: true,
      });
      if (!ok) return;
    }
    setBusy(true);
    try {
      const res = await post<AbuseSweepResult>("/v1/admin/abuse/sweep", {
        dry_run: dryRun,
        since_days: windowDays,
      });
      setLastSweep(res);
      if (dryRun) {
        toast(T.ab.autoDryRunResult(res.scanned, res.matched, res.domains_to_block.length), "ok");
      } else {
        toast(T.ab.autoSweepDone(res.matched, res.disabled, res.domains_blocked.length), "ok");
        invalidate("/v1/admin/abuse/auto", "/v1/admin/analytics/abuse", "/v1/admin/accounts", "/v1/admin/overview");
        await autoQ.reload();
      }
    } catch (e) {
      toast(e instanceof ApiError ? `${e.code}: ${e.message}` : String(e), "bad");
    } finally {
      setBusy(false);
    }
  };

  const addDomains = async (e: React.FormEvent) => {
    e.preventDefault();
    const list = domainInput
      .split(/[\s,;]+/)
      .map((x) => x.trim().toLowerCase())
      .filter(Boolean);
    if (!list.length) return;
    setBusy(true);
    try {
      const res = await post<{ added: string[] }>("/v1/admin/abuse/domains", { add: list });
      setDomainInput("");
      toast(T.ab.autoDomainAdded(res.added.length), "ok");
      await autoQ.reload();
    } catch (e) {
      toast(e instanceof ApiError ? `${e.code}: ${e.message}` : String(e), "bad");
    } finally {
      setBusy(false);
    }
  };

  const removeDomain = async (domain: string) => {
    setBusy(true);
    try {
      await post("/v1/admin/abuse/domains", { remove: [domain] });
      toast(T.ab.autoDomainRemoved(domain), "ok");
      await autoQ.reload();
    } catch (e) {
      toast(e instanceof ApiError ? `${e.code}: ${e.message}` : String(e), "bad");
    } finally {
      setBusy(false);
    }
  };

  const d = autoQ.data;
  return (
    <Panel
      title={
        <span className="inline-flex items-center gap-2">
          <span>{T.ab.autoTitle}</span>
          {d && <Pill tone={d.enabled ? "ok" : "warn"}>{d.enabled ? T.g.on : T.g.off}</Pill>}
        </span>
      }
      sub={T.ab.autoSub}
      right={
        <div className="flex flex-wrap gap-2">
          <Btn size="sm" onClick={() => void runSweep(true)} disabled={busy}>
            {T.ab.autoDryRun}
          </Btn>
          <Btn size="sm" variant="danger" onClick={() => void runSweep(false)} disabled={busy}>
            {T.ab.autoSweepNow}
          </Btn>
        </div>
      }
    >
      {d && (
        <div className="flex flex-col gap-3">
          <Kpis>
            <Kpi flat small label={T.ab.autoStatic} value={fmt(d.static_blocked_domains)} />
            <Kpi flat small label={T.ab.autoDynamic} value={fmt(d.dynamic_blocked_domains.length)} tone={d.dynamic_blocked_domains.length ? "accent" : ""} />
            <Kpi flat small label={T.ab.autoRecent} value={fmt(d.recent_events.length)} />
          </Kpis>

          {lastSweep && (
            <div className="rounded-lg border border-line bg-panel-2 px-3 py-2 text-[12.5px]">
              <div className="font-medium">
                {lastSweep.dry_run
                  ? T.ab.autoDryRunResult(lastSweep.scanned, lastSweep.matched, lastSweep.domains_to_block.length)
                  : T.ab.autoSweepDone(lastSweep.matched, lastSweep.disabled, lastSweep.domains_blocked.length)}
                {lastSweep.reclaimed_cny > 0 ? ` · ${money(lastSweep.reclaimed_cny)}` : ""}
              </div>
              {lastSweep.findings.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {lastSweep.findings.slice(0, 12).map((f, idx) => (
                    <Pill key={`${f.rule}-${f.target}-${idx}`} tone="warn">
                      <code>{f.rule}</code> · {f.target} ({f.accounts})
                    </Pill>
                  ))}
                </div>
              )}
            </div>
          )}

          <div className="flex flex-col gap-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[12.5px] font-medium text-ink-2">{T.ab.autoDomainsTitle}</span>
              <form className="flex items-center gap-2" onSubmit={(e) => void addDomains(e)}>
                <input
                  className="inp w-64"
                  value={domainInput}
                  onChange={(e) => setDomainInput(e.target.value)}
                  placeholder={T.ab.autoDomainsHint}
                  disabled={busy}
                />
                <Btn size="sm" type="submit" disabled={busy || !domainInput.trim()}>
                  {T.ab.autoAddDomain}
                </Btn>
              </form>
            </div>
            {d.dynamic_blocked_domains.length === 0 ? (
              <div className="hint text-[12px]">{T.ab.autoNoDomains}</div>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {d.dynamic_blocked_domains.map((dom) => (
                  <span key={dom} className="inline-flex items-center gap-1 rounded-full border border-line bg-panel-2 px-2.5 py-0.5 text-[12px]">
                    <code>{dom}</code>
                    <button
                      type="button"
                      className="text-ink-3 hover:text-bad"
                      onClick={() => void removeDomain(dom)}
                      disabled={busy}
                      aria-label={`Remove ${dom}`}
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>

          {d.recent_events.length > 0 && (
            <div>
              <div className="mb-1.5 text-[12.5px] font-medium text-ink-2">{T.ab.autoRecent}</div>
              <DataTable
                rows={d.recent_events}
                rowKey={(r) => r.id}
                defaultSort="ts"
                limit={10}
                columns={[
                  { key: "ts", label: T.g.time, num: true, render: (r) => when(r.ts) },
                  { key: "who", label: T.g.account, sortable: false, render: (r) => (r.account_id ? <Who id={r.account_id} hint={r.hint} /> : "·") },
                  { key: "kind", label: T.ac.evCols.kind, render: (r) => <Pill tone={r.kind.includes("disabled") || r.kind.includes("blocked") ? "bad" : "warn"}>{nameOf(T.events, r.kind)}</Pill> },
                  { key: "detail", label: T.ac.evCols.detail, wrap: true, sortable: false, render: (r) => <span className="inline-block max-w-[360px] truncate align-middle" title={r.detail}>{r.detail}</span> },
                  { key: "ip", label: T.ac.evCols.ip, render: (r) => <IpChip ip={r.ip} /> },
                ]}
              />
            </div>
          )}
        </div>
      )}
    </Panel>
  );
}

export function Abuse({ days }: PageProps) {
  const T = useT();
  const q = useData<AbuseT>(`/v1/admin/analytics/abuse?days=${days}`, { poll: 300_000 });
  return (
    <>
      <AutoAbusePanel days={days} />
      <Loaded q={q}>
        {(d) => {
          const s = d.summary;
          const tag = (app: boolean) => (app ? <Pill tone="ok">{T.ab.appTag}</Pill> : <Pill tone="bad">{T.ab.scriptTag}</Pill>);
          return (
            <>
              <Note>{T.ab.intro}</Note>
              <Kpis>
                <Kpi label={T.ab.nonAppReq} value={fmt(s.non_app_requests)} sub={`${pct(s.non_app_request_share, 1)} / ${fmt(s.requests)}`} tone={s.non_app_request_share > 0.2 ? "bad" : s.non_app_request_share > 0.05 ? "warn" : ""} />
                <Kpi label={T.ab.nonAppCost} value={money(s.non_app_cost_cny)} sub={pct(s.non_app_cost_share, 1)} tone={s.non_app_cost_share > 0.2 ? "bad" : s.non_app_cost_share > 0.05 ? "warn" : ""} />
                <Kpi label={T.ab.nonAppAccounts} value={fmt(s.non_app_accounts)} />
                <Kpi label={T.ab.families} value={fmt(s.families)} />
                <Kpi label={T.ab.shared} value={fmt(d.shared_addresses.length)} sub={T.ab.sharedSub} small />
                <Kpi label={T.ab.suspects} value={fmt(d.suspects.length)} small />
              </Kpis>
              <Panel title={T.ab.refused} sub={d.apps_only ? T.ab.refusedOn : T.ab.refusedOff} right={<a href="#controls" className="btn sm">{T.nav.controls} →</a>} pad={false}>
                {d.refused.length === 0 ? (
                  <div className="hint px-4 py-3">{T.ab.refusedNone}</div>
                ) : (
                  <DataTable
                    rows={d.refused}
                    rowKey={(r) => r.family}
                    defaultSort="requests"
                    limit={30}
                    columns={[
                      { key: "family", label: T.ab.family, render: (r) => <code>{r.family}</code> },
                      { key: "requests", label: T.g.requests, num: true, render: (r) => fmt(r.requests) },
                      { key: "accounts", label: T.g.accounts, num: true, render: (r) => fmt(r.accounts) },
                      { key: "last_ts", label: T.g.last, num: true, render: (r) => <Ago ts={r.last_ts} /> },
                    ]}
                  />
                )}
              </Panel>
              <Panel title={T.ab.families} pad={false}>
                <DataTable
                  rows={d.families}
                  rowKey={(f) => f.family}
                  defaultSort="requests"
                  limit={30}
                  columns={[
                    { key: "family", label: T.ab.family, render: (f) => <code>{f.family}</code> },
                    { key: "app", label: T.pl.app, render: (f) => tag(f.app) },
                    { key: "platform", label: T.g.platform, render: (f) => <PlatformPill platform={f.platform} /> },
                    { key: "requests", label: T.g.requests, num: true, render: (f) => fmt(f.requests) },
                    { key: "request_share", label: T.ab.reqShare, num: true, render: (f) => pct(f.request_share, 1) },
                    { key: "accounts", label: T.g.accounts, num: true, render: (f) => fmt(f.accounts) },
                    { key: "cost_cny", label: T.g.cost, num: true, render: (f) => money(f.cost_cny) },
                    { key: "cost_share", label: T.ab.costShare, num: true, render: (f) => pct(f.cost_share, 1) },
                    { key: "avg_prompt_tokens", label: T.ab.avgIn, num: true, hideSm: true, render: (f) => fmt(f.avg_prompt_tokens) },
                    { key: "avg_completion_tokens", label: T.ab.avgOut, num: true, hideSm: true, render: (f) => fmt(f.avg_completion_tokens) },
                    { key: "distinct_uas", label: T.ab.uas, num: true, hideSm: true, render: (f) => fmt(f.distinct_uas) },
                  ]}
                />
              </Panel>
              <Grid cols={2}>
                <Panel title={T.ab.signIns}>
                  <Ranks rows={d.sign_ins.map((r) => ({ name: <span className="inline-flex items-center gap-2"><code>{r.family}</code>{tag(r.app)}</span>, value: r.sign_ins, sub: `${fmt(r.accounts)} ${T.g.accounts}`, color: r.app ? "var(--ok)" : "var(--bad)" }))} limit={15} showShare />
                </Panel>
                <Panel title={T.ab.lastClient}>
                  <Ranks rows={d.accounts_by_last_client.map((r) => ({ name: <span className="inline-flex items-center gap-2"><code>{r.family}</code>{tag(r.app)}</span>, value: r.accounts, sub: r.disabled ? T.ab.disabledN(r.disabled) : undefined, color: r.app ? "var(--ok)" : "var(--bad)" }))} limit={15} showShare />
                </Panel>
              </Grid>
              <Panel title={T.ab.suspects} pad={false}>
                <DataTable
                  rows={d.suspects}
                  rowKey={(a) => a.account_id}
                  defaultSort="requests"
                  limit={30}
                  columns={[
                    { key: "who", label: T.g.account, sortable: false, render: (a) => <Who id={a.account_id} hint={a.hint} identifier={a.identifier} channel={a.channel} disabled={a.disabled} member={a.member} /> },
                    { key: "family", label: T.ab.family, render: (a) => <code>{a.family}</code> },
                    { key: "ua", label: T.ab.ua, hideSm: true, render: (a) => <span className="hint inline-block max-w-[260px] truncate align-middle" title={a.ua}>{a.ua}</span> },
                    { key: "requests", label: T.g.requests, num: true, render: (a) => fmt(a.requests) },
                    { key: "avg_prompt_tokens", label: T.ab.avgIn, num: true, render: (a) => fmt(a.avg_prompt_tokens) },
                    { key: "cost_cny", label: T.g.cost, num: true, render: (a) => money(a.cost_cny) },
                    { key: "created_at", label: T.g.created, num: true, render: (a) => <Ago ts={a.created_at} /> },
                    { key: "last_ts", label: T.g.last, num: true, render: (a) => <Ago ts={a.last_ts} /> },
                  ]}
                />
              </Panel>
              <Panel title={T.ab.shared} sub={T.ab.sharedSub} pad={false}>
                <DataTable
                  rows={d.shared_addresses}
                  rowKey={(a) => a.ip}
                  defaultSort="accounts"
                  limit={30}
                  columns={[
                    { key: "ip", label: T.ad.title(""), render: (a) => <IpChip ip={a.ip} /> },
                    { key: "accounts", label: T.g.accounts, num: true, render: (a) => fmt(a.accounts) },
                    { key: "disabled", label: T.g.disabled, num: true, render: (a) => fmt(a.disabled) },
                    { key: "first_at", label: T.g.first, num: true, render: (a) => <Ago ts={a.first_at} /> },
                    { key: "last_at", label: T.g.last, num: true, render: (a) => <Ago ts={a.last_at} /> },
                  ]}
                />
              </Panel>
              <div className="hint">{nameOf(T.platforms, "other")}: {T.pl.notApp}</div>
            </>
          );
        }}
      </Loaded>
    </>
  );
}
