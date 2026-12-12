/** The model endpoint right now: the gate, the requests under way, the last hour minute by
 *  minute, latency percentiles, and the calls that just ended. Click any running or recent row
 *  to inspect the user's question, live streaming output, and full Turn details immediately. */

import { useEffect, useMemo, useState } from "react";
import { clock, compact, fmt, ms, pct, when } from "../lib/format";
import { useData, useNow } from "../lib/hooks";
import { nameOf, useT } from "../lib/i18n";
import { hashOf } from "../lib/router";
import type { Live, LiveCallResponse, LiveSummary, UpstreamGate } from "../lib/types";
import { Bars, Legend, Lines, statusColor } from "../ui/charts";
import { Btn, Drawer, Failed, Grid, Kpi, Loading, Note, Panel, Pill, Search, cx } from "../ui/primitives";
import { Flags, PlatformPill, StatusPill, Who } from "../ui/who";
import { GatePanel } from "./GatePanel";
import { CallDrawer, TurnCard } from "./Turns";
import { Loaded, Updated } from "./common";

type Verdict = "smooth" | "busy" | "saturated";
const verdictOf = (s: LiveSummary, gates: UpstreamGate[]): Verdict => {
  if (gates.some((gate) => gate.waiting > 0 && gate.active >= gate.limit)) return "saturated";
  if (s.waited_share > 0.25 || s.p95_wait_ms > 2000) return "saturated";
  if (s.waited_share > 0.05 || s.p95_wait_ms > 500 || gates.some((gate) => gate.active >= gate.limit * 0.75)) return "busy";
  return "smooth";
};

function Summary({ s, title }: { s: LiveSummary; title: string }) {
  const T = useT();
  const errRate = s.requests ? s.errors / s.requests : 0;
  return (
    <Panel title={title} sub={`${fmt(s.requests)} ${T.g.requests} · ${fmt(s.accounts)} ${T.g.accounts}`}>
      <div className="grid grid-cols-2 gap-x-3 gap-y-2 md:grid-cols-4">
        <Kpi flat small label={T.lv.p50ttft} value={ms(s.p50_ttft_ms)} tone={s.p50_ttft_ms > 3000 ? "warn" : ""} />
        <Kpi flat small label={T.lv.p95ttft} value={ms(s.p95_ttft_ms)} tone={s.p95_ttft_ms > 8000 ? "bad" : s.p95_ttft_ms > 4000 ? "warn" : ""} />
        <Kpi flat small label={T.lv.p50total} value={ms(s.p50_total_ms)} />
        <Kpi flat small label={T.lv.p95total} value={ms(s.p95_total_ms)} />
        <Kpi flat small label={T.lv.waitedShare} value={pct(s.waited_share, 1)} tone={s.waited_share > 0.25 ? "bad" : s.waited_share > 0.05 ? "warn" : "ok"} />
        <Kpi flat small label={T.lv.p95wait} value={ms(s.p95_wait_ms)} tone={s.p95_wait_ms > 2000 ? "bad" : s.p95_wait_ms > 500 ? "warn" : ""} />
        <Kpi flat small label={T.lv.errRate} value={pct(errRate, 1)} sub={`${fmt(s.errors)} ${T.g.errors} · ${fmt(s.refused)} ${T.g.refused}`} tone={errRate > 0.1 ? "bad" : errRate > 0.03 ? "warn" : ""} />
        <Kpi flat small label={T.lv.tokensPerS} value={fmt(s.tokens_out_per_s)} sub={`${compact(s.tokens_out)} ${T.g.tokensOut}`} />
      </div>
      <div className="mt-3 flex flex-wrap gap-1.5">
        {Object.entries(s.by_status)
          .sort((a, b) => b[1] - a[1])
          .map(([k, v]) => (
            <span key={k} className="pill" style={{ color: statusColor(k) }}>
              {nameOf(T.statuses, k)} {fmt(v)}
            </span>
          ))}
        <Pill>{T.g.hands} {fmt(s.hands)}</Pill>
        <Pill>{T.g.images} {fmt(s.with_images)}</Pill>
        <Pill>{T.lv.streamShare} {pct(s.stream_share)}</Pill>
      </div>
    </Panel>
  );
}

/** Slide-over drawer for inspecting any live (in-flight) or recently finished request:
 *  immediately shows what question the user asked, live streaming reply, tools called,
 *  and once recorded, embeds the full Turn view. */
function LiveCallDrawer({ requestId, onClose, onWhole }: { requestId: string; onClose: () => void; onWhole: (id: string) => void }) {
  const T = useT();
  const [settled, setSettled] = useState(false);
  useEffect(() => {
    setSettled(false);
  }, [requestId]);
  const q = useData<LiveCallResponse>(`/v1/admin/live/call/${encodeURIComponent(requestId)}`, { poll: settled ? 0 : 1500, maxAge: 500 });
  const live = q.data?.live ?? null;
  const turn = q.data?.turn ?? null;
  const inFlight = Boolean(live?.in_flight);
  useEffect(() => {
    if (q.data && !q.data.live?.in_flight && (q.data.recorded || q.data.live?.content_hidden)) {
      setSettled(true);
    }
  }, [q.data]);
  const accountId = live?.account_id || turn?.account_id || "";
  const hint = live?.hint || turn?.hint || "";
  const conv = live?.conversation || turn?.conversation || "";
  const model = live?.model || turn?.models?.[0] || "";
  const platform = live?.platform || turn?.platform || "";

  return (
    <Drawer
      title={
        <span className="inline-flex items-center gap-2">
          <span>{T.lv.liveDetail}</span>
          {inFlight ? (
            <Pill tone={live?.phase === "waiting" ? "bad" : live?.phase === "streaming" ? "ok" : "accent"} className={live?.phase === "waiting" ? "pulse" : ""}>
              {live?.phase ? T.phases[live.phase] : T.lv.liveRunning}
            </Pill>
          ) : live?.status ? (
            <StatusPill status={live.status} detail={live.detail} />
          ) : null}
        </span>
      }
      sub={
        <span className="inline-flex flex-wrap items-center gap-2">
          <code>{requestId}</code>
          <span>· {inFlight ? T.lv.liveRunning : T.lv.liveDone}</span>
        </span>
      }
      onClose={onClose}
      width={860}
    >
      {q.error && !q.data ? (
        <Failed error={q.error.status === 403 ? T.lv.noDataPerm : q.error.message} onRetry={() => void q.reload()} />
      ) : !q.data ? (
        <Loading />
      ) : (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-panel-2 px-3 py-2 text-[12px] text-ink-3">
            {live?.ts ? <span>{when(live.ts)}</span> : turn?.ts0 ? <span>{when(turn.ts0)}</span> : null}
            {accountId && <Who id={accountId} hint={hint} />}
            {platform && <PlatformPill platform={platform} />}
            {model && <code>{model}</code>}
            {live && (
              <>
                <span>{T.g.wait} {ms(live.wait_ms)}</span>
                <span>{T.g.ttft} {live.ttft_ms === null ? "·" : ms(live.ttft_ms)}</span>
                {live.in_flight && live.age_ms !== undefined && <span>{T.g.age} {ms(live.age_ms)}</span>}
                {!live.in_flight && live.total_ms !== undefined && <span>{T.g.totalTime} {ms(live.total_ms)}</span>}
                {live.in_flight && <span>{fmt(live.tokens_out ?? 0)} {T.lv.tokens}</span>}
                {!live.in_flight && (
                  <span>{T.tu.tokens(compact(live.prompt_tokens ?? 0), compact(live.completion_tokens ?? 0))}</span>
                )}
              </>
            )}
            <div className="ml-auto flex flex-wrap gap-2">
              {accountId && (
                <a className="text-accent text-[12px]" href={hashOf("turns", { account: accountId, conversation: conv || undefined })} onClick={onClose}>
                  {conv ? T.lv.viewConversation : T.lv.viewFullTurn} →
                </a>
              )}
              {q.data.recorded && (
                <button type="button" className="text-accent text-[12px]" onClick={() => onWhole(requestId)}>
                  {T.tu.whole}
                </button>
              )}
            </div>
          </div>

          {live && (
            <>
              <div className="rounded-lg border border-accent/30 bg-accent-soft/40 px-3 py-2.5">
                <div className="mb-1 flex items-center gap-2 text-[11.5px] font-medium text-accent">
                  <span>{T.lv.question}</span>
                  {live.images > 0 && <Pill tone="accent">{T.g.images} {live.images}</Pill>}
                  {live.hands && <Pill tone="violet">{T.g.hands}</Pill>}
                  {live.messages ? <span className="hint font-normal">· {T.tu.saw(live.messages)}</span> : null}
                </div>
                {live.question ? (
                  <pre className="font-sans text-[13px] leading-relaxed whitespace-pre-wrap break-words">{live.question}</pre>
                ) : (
                  <div className="hint text-[12.5px]">{T.lv.noQuestion}</div>
                )}
              </div>

              {live.tools_called && live.tools_called.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
                  <span className="hint">{T.lv.toolsCalled}:</span>
                  {live.tools_called.map((name, i) => (
                    <code key={`${name}-${i}`} className="rounded border border-violet/30 bg-violet-soft/40 px-1.5 py-0.5 text-violet">
                      {name}
                    </code>
                  ))}
                </div>
              )}

              {(live.reply || live.in_flight) && (
                <div className="rounded-lg border border-ok/30 bg-ok-soft/30 px-3 py-2.5">
                  <div className="mb-1 text-[11.5px] font-medium text-ok">{T.lv.streamingReply}</div>
                  {live.reply ? (
                    <pre className="font-sans text-[13px] leading-relaxed whitespace-pre-wrap break-words">{live.reply}</pre>
                  ) : (
                    <div className="hint text-[12.5px]">{live.phase ? T.phases[live.phase] : "…"}</div>
                  )}
                </div>
              )}
            </>
          )}

          {turn && (
            <div className="mt-1 flex flex-col gap-2">
              <div className="text-[12px] font-medium text-ink-2">{T.lv.fullTurnSection}</div>
              <TurnCard t={turn} onWhole={onWhole} defaultOpen />
            </div>
          )}
        </div>
      )}
    </Drawer>
  );
}

export function LivePage() {
  const T = useT();
  const [paused, setPaused] = useState(false);
  const [filter, setFilter] = useState("");
  const [onlyIssues, setOnlyIssues] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [wholeId, setWholeId] = useState<string | null>(null);
  const q = useData<Live>("/v1/admin/live", { poll: paused ? 0 : 3000, maxAge: 1000 });
  const nowS = useNow(1000);
  const view = useMemo(() => q.data, [q.data]);
  const needle = filter.trim().toLowerCase();

  return (
    <Loaded q={q}>
      {() => {
        const d = view!;
        const modelGates = Object.entries(d.model_gates ?? {});
        const verdict = verdictOf(d.last_10m, modelGates.length ? modelGates.map(([, gate]) => gate) : [d.gate]);
        const labels = d.minutes.map((m) => clock(m.t));
        const now = nowS * 1000;
        const drift = Math.max(0, Math.round((now - q.at) / 1000));
        const showQ = Boolean(d.can_read_data);

        const matchRow = (r: { account?: string; account_id?: string; hint?: string; model?: string; platform?: string; question_preview?: string }) => {
          if (!needle) return true;
          return [r.account, r.account_id, r.hint, r.model, r.platform, r.question_preview].some((v) => String(v || "").toLowerCase().includes(needle));
        };

        const runningRows = d.running.filter((r) => {
          if (!matchRow(r)) return false;
          if (onlyIssues) return r.phase === "waiting" || r.wait_ms > 500 || r.retries > 0 || r.age_ms > 15_000;
          return true;
        });

        const recentRows = d.recent.filter((r) => {
          if (!matchRow(r)) return false;
          if (onlyIssues) return r.status !== "ok" || r.wait_ms > 500 || r.retries > 0 || r.total_ms > 20_000;
          return true;
        });

        const openRow = (reqId?: string) => {
          if (!reqId) return;
          setSelectedId(reqId);
        };

        return (
          <>
            <Note tone={verdict === "smooth" ? "ok" : verdict === "busy" ? "warn" : "bad"}>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                <span className="font-medium">{verdict === "smooth" ? T.lv.verdictSmooth : verdict === "busy" ? T.lv.verdictBusy : T.lv.verdictSaturated}</span>
                {paused && <Pill tone="warn">{T.lv.pausedTag}</Pill>}
                <span className="ml-auto flex items-center gap-2">
                  <Btn size="sm" onClick={() => setPaused((p) => !p)}>{paused ? T.lv.resume : T.lv.pause}</Btn>
                  <span className="opacity-70">
                    <Updated at={q.at} />
                    {drift > 6 && !paused && <span className="ml-2">({drift} s)</span>}
                  </span>
                </span>
              </div>
              <div className="mt-1 text-[12px] opacity-80">{T.lv.verdictHow}</div>
            </Note>
            <Grid cols={3}>
              <GatePanel gate={d.gate} models={modelGates} />
              <Panel title={T.lv.inFlight} sub={T.lv.inFlightSub(d.in_flight.accounts, d.in_flight.limit)}>
                <div className="kpi">
                  <div className="v">{d.in_flight.requests}</div>
                  <div className="sub">{T.lv.running(d.running.length)}</div>
                </div>
                <div className="mt-3 flex flex-wrap gap-1.5">
                  {(["waiting", "upstream", "streaming"] as const).map((ph) => {
                    const n = d.running.filter((r) => r.phase === ph).length;
                    return (
                      <Pill key={ph} tone={ph === "waiting" ? (n ? "bad" : "") : ph === "streaming" ? "ok" : "accent"}>
                        {T.phases[ph]} {n}
                      </Pill>
                    );
                  })}
                </div>
              </Panel>
              <Panel title={T.lv.hub} sub={d.hub ? T.lv.hubSub(d.hub.accounts_online, d.hub.pending_calls) : T.lv.noHub}>
                <div className="kpi">
                  <div className="v">{d.hub ? fmt(d.hub.online) : "·"}</div>
                  <div className="sub">{T.g.devices} · {T.g.online}</div>
                </div>
                <div className="mt-3 grid grid-cols-2 gap-x-3 gap-y-1 text-[12px] text-ink-2">
                  {!modelGates.length && <>
                    <span>{T.lv.concurrency}</span>
                    <span className="text-right">{d.settings.chat_concurrency}</span>
                  </>}
                  <span>{T.lv.maxInFlight}</span>
                  <span className="text-right">{d.settings.max_in_flight}</span>
                  <span>{T.lv.timeout}</span>
                  <span className="text-right">{d.settings.upstream_timeout_s} s</span>
                  <span>{T.lv.retries}</span>
                  <span className="text-right">{d.settings.chat_retries}</span>
                </div>
              </Panel>
            </Grid>
            <Panel
              title={T.lv.running(runningRows.length)}
              sub={showQ ? T.lv.clickRowHint : T.lv.noDataPerm}
              right={
                <div className="flex flex-wrap items-center gap-2">
                  <Search value={filter} onChange={setFilter} placeholder={T.lv.searchHint} className="w-52" />
                  <button type="button" className={cx("chip", onlyIssues && "on")} onClick={() => setOnlyIssues((v) => !v)}>
                    {T.lv.onlyIssues}
                  </button>
                </div>
              }
              pad={false}
            >
              {runningRows.length ? (
                <div className="scroll-x">
                  <table className="tbl">
                    <thead>
                      <tr>
                        <th>{T.g.time}</th>
                        <th>{T.lv.account}</th>
                        {showQ && <th>{T.lv.question}</th>}
                        <th>{T.g.platform}</th>
                        <th>{T.g.model}</th>
                        <th>{T.g.phase}</th>
                        <th className="num">{T.g.age}</th>
                        <th className="num">{T.g.wait}</th>
                        <th className="num">{T.g.ttft}</th>
                        <th className="num">{T.lv.tokens}</th>
                        <th>{T.lv.flags}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {runningRows.map((r) => {
                        const clickable = showQ && Boolean(r.request_id || r.id);
                        return (
                          <tr
                            key={r.request_id || r.id}
                            className={cx(clickable && "cursor-pointer hover:bg-accent-soft/20")}
                            onClick={() => clickable && openRow(r.request_id || String(r.id))}
                          >
                            <td>{clock(r.ts, true)}</td>
                            <td onClick={(e) => e.stopPropagation()}>
                              {r.account_id ? <Who id={r.account_id} hint={r.hint} /> : <code>{r.account}</code>}
                            </td>
                            {showQ && (
                              <td className="max-w-[320px]">
                                <div className="truncate text-[12.5px] text-ink" title={r.question_preview || ""}>
                                  {r.question_preview || <span className="hint">·</span>}
                                </div>
                              </td>
                            )}
                            <td>
                              <PlatformPill platform={r.platform} />
                            </td>
                            <td>
                              <code>{r.model}</code>
                            </td>
                            <td>
                              <Pill tone={r.phase === "waiting" ? "bad" : r.phase === "streaming" ? "ok" : "accent"} className={r.phase === "waiting" ? "pulse" : ""}>
                                {T.phases[r.phase]}
                              </Pill>
                            </td>
                            <td className="num">{ms(r.age_ms)}</td>
                            <td className={cx("num", r.wait_ms > 500 && "text-warn")}>{ms(r.wait_ms)}</td>
                            <td className="num">{r.ttft_ms === null ? "·" : ms(r.ttft_ms)}</td>
                            <td className="num">{fmt(r.tokens_out)}</td>
                            <td>
                              <Flags hands={r.hands} images={r.images} stream={r.stream} retries={r.retries} />
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="hint px-4 py-6 text-center">{T.lv.noneRunning}</div>
              )}
            </Panel>
            <Panel
              title={T.lv.recent}
              sub={
                (showQ ? T.lv.clickRowHint + " · " : "") +
                T.lv.sinceStart(clock(d.since_start.started_at)) +
                " · " +
                Object.entries(d.since_start.counts)
                  .filter(([, v]) => v)
                  .map(([k, v]) => `${nameOf(T.statuses, k)} ${fmt(v)}`)
                  .join(" · ")
              }
              pad={false}
            >
              <div className="scroll-x" style={{ maxHeight: 520, overflowY: "auto" }}>
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>{T.g.time}</th>
                      <th>{T.lv.account}</th>
                      {showQ && <th>{T.lv.question}</th>}
                      <th>{T.g.platform}</th>
                      <th className="hide-sm">{T.g.model}</th>
                      <th>{T.g.status}</th>
                      <th className="num">{T.g.wait}</th>
                      <th className="num">{T.g.ttft}</th>
                      <th className="num">{T.g.totalTime}</th>
                      <th className="num">{T.lv.tokens}</th>
                      <th>{T.lv.flags}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {recentRows.map((r, i) => {
                      const clickable = showQ && Boolean(r.request_id);
                      return (
                        <tr
                          key={`${r.request_id || r.ts}-${i}`}
                          className={cx(clickable && "cursor-pointer hover:bg-accent-soft/20")}
                          onClick={() => clickable && openRow(r.request_id)}
                        >
                          <td>{clock(r.ts, true)}</td>
                          <td onClick={(e) => e.stopPropagation()}>
                            {r.account_id ? <Who id={r.account_id} hint={r.hint} /> : <code>{r.account}</code>}
                          </td>
                          {showQ && (
                            <td className="max-w-[320px]">
                              <div className="truncate text-[12.5px] text-ink" title={r.question_preview || ""}>
                                {r.question_preview || <span className="hint">{r.request_id ? T.tu.expand : "·"}</span>}
                              </div>
                            </td>
                          )}
                          <td>
                            <PlatformPill platform={r.platform} />
                          </td>
                          <td className="hide-sm">
                            <code>{r.model}</code>
                          </td>
                          <td>
                            <StatusPill status={r.status} detail={r.detail} />
                            {r.detail && r.status !== "ok" && <span className="hint ml-1.5 inline-block max-w-[180px] truncate align-middle">{r.detail}</span>}
                          </td>
                          <td className={cx("num", r.wait_ms > 500 && "text-warn")}>{ms(r.wait_ms)}</td>
                          <td className="num">{r.status === "ok" ? ms(r.ttft_ms) : "·"}</td>
                          <td className="num">{ms(r.total_ms)}</td>
                          <td className="num" title={`${fmt(r.prompt_tokens)} in`}>
                            {fmt(r.completion_tokens)}
                          </td>
                          <td>
                            <Flags hands={r.hands} images={r.images} tools={r.tools} stream={r.stream} retries={r.retries} />
                          </td>
                        </tr>
                      );
                    })}
                    {!recentRows.length && (
                      <tr>
                        <td colSpan={showQ ? 11 : 10} className="hint py-6 text-center">
                          {T.g.none}
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </Panel>
            <Grid cols={2}>
              <Summary s={d.last_10m} title={T.lv.last10} />
              <Summary s={d.last_hour} title={T.lv.lastHour} />
            </Grid>
            <Panel title={T.lv.perMinute} sub={T.lv.pollNote}>
              <Bars
                series={[
                  { name: T.lv.legendOk, values: d.minutes.map((m) => m.ok), color: "var(--ok)" },
                  { name: T.lv.legendErr, values: d.minutes.map((m) => m.errors), color: "var(--bad)" },
                  { name: T.lv.legendRefused, values: d.minutes.map((m) => m.refused), color: "var(--violet)" },
                  { name: T.g.other, values: d.minutes.map((m) => Math.max(0, m.n - m.ok - m.errors - m.refused)), color: "var(--ink-3)" },
                ]}
                lines={[{ name: T.lv.legendWaited, values: d.minutes.map((m) => m.waited), color: "var(--warn)" }]}
                labels={labels}
                height={150}
              />
              <Legend
                className="mt-2"
                items={[
                  { name: T.lv.legendOk, color: "var(--ok)" },
                  { name: T.lv.legendErr, color: "var(--bad)" },
                  { name: T.lv.legendRefused, color: "var(--violet)" },
                  { name: T.lv.legendWaited, color: "var(--warn)" },
                ]}
              />
            </Panel>
            <Grid cols={2}>
              <Panel title={T.lv.latencyMinute}>
                <Lines
                  series={[
                    { name: T.lv.p50ttft, values: d.minutes.map((m) => m.p50_ttft), color: "var(--c1)" },
                    { name: T.lv.p95total, values: d.minutes.map((m) => m.p95_total), color: "var(--c4)" },
                    { name: T.lv.p95wait, values: d.minutes.map((m) => m.p95_wait), color: "var(--warn)" },
                  ]}
                  labels={labels}
                  format={ms}
                  height={150}
                  fill={false}
                />
                <Legend
                  className="mt-2"
                  items={[
                    { name: T.lv.p50ttft, color: "var(--c1)" },
                    { name: T.lv.p95total, color: "var(--c4)" },
                    { name: T.lv.p95wait, color: "var(--warn)" },
                  ]}
                />
              </Panel>
              <Panel title={T.lv.tokensMinute}>
                <Bars series={[{ name: T.g.tokensOut, values: d.minutes.map((m) => m.tokens_out), color: "var(--c5)" }]} labels={labels} format={compact} height={150} />
              </Panel>
            </Grid>
            {selectedId && (
              <LiveCallDrawer
                requestId={selectedId}
                onClose={() => setSelectedId(null)}
                onWhole={(id) => {
                  setWholeId(id);
                }}
              />
            )}
            {wholeId && <CallDrawer id={wholeId} onClose={() => setWholeId(null)} />}
          </>
        );
      }}
    </Loaded>
  );
}
