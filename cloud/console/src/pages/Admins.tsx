/** Multi-admin management and immutable audit log page (`admins.manage` permission). */

import { useState } from "react";
import { del, post, put, qs } from "../lib/api";
import { ALL_PERMS, useAdmin } from "../lib/admin";
import { ago, when } from "../lib/format";
import { useData } from "../lib/hooks";
import { useLang, useT } from "../lib/i18n";
import type { AdminAuditRow, AdminPerm, AdminsListResponse, AdminUserRow } from "../lib/types";
import { Btn, Field, Kpi, Kpis, Modal, Panel, Pill, Seg, useDialog, useToast } from "../ui/primitives";

const ROLE_ORDER = ["super_admin", "operator", "support", "analyst", "custom"] as const;

export function AdminsPage() {
  const T = useT();
  const { lang } = useLang();
  const zh = lang === "zh";
  const toast = useToast();
  const ask = useDialog();
  const { admin: currentAdmin } = useAdmin();

  const [tab, setTab] = useState<"users" | "audit">("users");
  const [auditActor, setAuditActor] = useState("");
  const [auditAction, setAuditAction] = useState("");
  const [editing, setEditing] = useState<AdminUserRow | "new" | null>(null);
  const [otpBanner, setOtpBanner] = useState<{ title: string; username: string; password: string } | null>(null);

  // Form state for create/edit modal
  const [formUsername, setFormUsername] = useState("");
  const [formDisplay, setFormDisplay] = useState("");
  const [formPassword, setFormPassword] = useState("");
  const [formRole, setFormRole] = useState<string>("analyst");
  const [formPerms, setFormPerms] = useState<AdminPerm[]>([]);
  const [formMustChange, setFormMustChange] = useState(true);
  const [saving, setSaving] = useState(false);

  const list = useData<AdminsListResponse>("/v1/admin/admins", { maxAge: 10_000 });
  const auditUrl = tab === "audit" ? `/v1/admin/audit-logs${qs({ limit: 150, actor: auditActor.trim(), action: auditAction.trim() })}` : null;
  const audit = useData<{ logs: AdminAuditRow[] }>(auditUrl, { maxAge: 5_000 });

  const admins = list.data?.admins ?? [];
  const rolesMap = list.data?.roles ?? {};
  const allPerms = list.data?.all_permissions ?? ALL_PERMS;

  const openCreate = () => {
    setFormUsername("");
    setFormDisplay("");
    setFormPassword("");
    setFormRole("analyst");
    setFormPerms(rolesMap.analyst ?? ["analytics.read", "users.read", "data.read", "system.read"]);
    setFormMustChange(true);
    setEditing("new");
  };

  const openEdit = (row: AdminUserRow) => {
    setFormUsername(row.username);
    setFormDisplay(row.display_name);
    setFormPassword("");
    setFormRole(row.role);
    setFormPerms(row.permissions);
    setFormMustChange(row.must_change_password);
    setEditing(row);
  };

  const selectRole = (r: string) => {
    setFormRole(r);
    if (r === "super_admin") setFormPerms([...allPerms]);
    else if (r !== "custom" && rolesMap[r]) setFormPerms([...rolesMap[r]]);
  };

  const togglePerm = (p: AdminPerm) => {
    const next = formPerms.includes(p) ? formPerms.filter((x) => x !== p) : [...formPerms, p];
    setFormPerms(next);
    if (formRole !== "custom") setFormRole("custom");
  };

  const submitForm = async () => {
    if (saving || !editing) return;
    setSaving(true);
    try {
      if (editing === "new") {
        const res = await post<{ admin: AdminUserRow; one_time_password?: string }>("/v1/admin/admins", {
          username: formUsername.trim(),
          display_name: formDisplay.trim(),
          password: formPassword.trim() || null,
          role: formRole,
          permissions: formRole === "super_admin" ? allPerms : formPerms,
          must_change_password: formMustChange,
        });
        setEditing(null);
        toast(T.adm.saved, "ok");
        if (res.one_time_password) {
          setOtpBanner({ title: T.adm.createdTitle, username: res.admin.username, password: res.one_time_password });
        }
      } else {
        await put(`/v1/admin/admins/${encodeURIComponent(editing.id)}`, {
          display_name: formDisplay.trim(),
          role: formRole,
          permissions: formRole === "super_admin" ? allPerms : formPerms,
          must_change_password: formMustChange,
        });
        setEditing(null);
        toast(T.adm.saved, "ok");
      }
      list.reload();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : T.g.failed, "bad");
    } finally {
      setSaving(false);
    }
  };

  const handleToggleDisabled = async (row: AdminUserRow) => {
    try {
      await put(`/v1/admin/admins/${encodeURIComponent(row.id)}`, { disabled: !row.disabled });
      toast(T.adm.saved, "ok");
      list.reload();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : T.g.failed, "bad");
    }
  };

  const handleResetPassword = async (row: AdminUserRow) => {
    const ok = await ask({ title: T.adm.resetPassword, body: T.adm.resetConfirm(row.username), danger: true });
    if (!ok) return;
    try {
      const res = await post<{ admin: AdminUserRow; one_time_password?: string }>(`/v1/admin/admins/${encodeURIComponent(row.id)}/reset-password`, {});
      if (res.one_time_password) {
        setOtpBanner({ title: T.adm.resetTitle, username: row.username, password: res.one_time_password });
      }
      toast(T.adm.saved, "ok");
      list.reload();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : T.g.failed, "bad");
    }
  };

  const handleRevoke = async (row: AdminUserRow) => {
    const ok = await ask({ title: T.adm.revokeSessions, body: T.adm.revokeConfirm(row.username), danger: true });
    if (!ok) return;
    try {
      const res = await post<{ revoked: number }>(`/v1/admin/admins/${encodeURIComponent(row.id)}/revoke-sessions`, {});
      toast(T.adm.revokedToast(res.revoked), "ok");
      list.reload();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : T.g.failed, "bad");
    }
  };

  const handleDelete = async (row: AdminUserRow) => {
    const ok = await ask({ title: T.g.delete, body: T.adm.deleteConfirm(row.username), danger: true, okLabel: T.g.delete });
    if (!ok) return;
    try {
      await del(`/v1/admin/admins/${encodeURIComponent(row.id)}`);
      toast(T.adm.deleted, "ok");
      list.reload();
    } catch (e: unknown) {
      toast(e instanceof Error ? e.message : T.g.failed, "bad");
    }
  };

  const activeCount = admins.filter((a) => !a.disabled).length;
  const superCount = admins.filter((a) => !a.disabled && (a.role === "super_admin" || a.permissions.includes("admins.manage"))).length;
  const disabledCount = admins.filter((a) => a.disabled).length;

  return (
    <>
      <Kpis>
        <Kpi label={T.adm.kpiTotal} value={admins.length} />
        <Kpi label={T.adm.kpiActive} value={activeCount} tone="ok" />
        <Kpi label={T.adm.kpiSuper} value={superCount} tone="accent" />
        <Kpi label={T.adm.kpiDisabled} value={disabledCount} tone={disabledCount > 0 ? "warn" : ""} />
      </Kpis>

      {otpBanner && (
        <Panel
          title={`${otpBanner.title} · ${otpBanner.username}`}
          sub={T.adm.otpHint}
          right={
            <div className="flex items-center gap-2">
              <Btn
                size="sm"
                variant="primary"
                onClick={() => {
                  void navigator.clipboard?.writeText(otpBanner.password);
                  toast(T.g.copied, "ok");
                }}
              >
                {T.g.copy}
              </Btn>
              <Btn size="sm" onClick={() => setOtpBanner(null)}>
                {T.g.close}
              </Btn>
            </div>
          }
        >
          <code className="block rounded-lg border border-line bg-panel-2 px-3 py-2 font-mono text-[14px] select-all">
            {otpBanner.password}
          </code>
        </Panel>
      )}

      <Panel
        title={T.adm.title}
        sub={T.adm.sub}
        right={
          <div className="flex flex-wrap items-center gap-2">
            <Seg
              options={[
                { id: "users" as const, label: T.adm.tabUsers },
                { id: "audit" as const, label: T.adm.tabAudit },
              ]}
              value={tab}
              onChange={setTab}
            />
            {tab === "users" && (
              <Btn variant="primary" size="sm" onClick={openCreate}>
                {T.adm.create}
              </Btn>
            )}
            <Btn size="sm" onClick={() => (tab === "users" ? list.reload() : audit.reload())}>
              {T.top.reload}
            </Btn>
          </div>
        }
      >
        {tab === "users" ? (
          <div className="overflow-x-auto">
            <table className="tbl w-full text-left">
              <thead>
                <tr>
                  <th>{T.adm.colUser}</th>
                  <th>{T.adm.colRole}</th>
                  <th>{T.adm.colPerms}</th>
                  <th>{T.adm.colStatus}</th>
                  <th>{T.adm.colLastLogin}</th>
                  <th className="text-right">{T.adm.colActions}</th>
                </tr>
              </thead>
              <tbody>
                {admins.map((row) => {
                  const isSelf = currentAdmin?.id === row.id;
                  return (
                    <tr key={row.id}>
                      <td>
                        <div className="font-medium">{row.username}</div>
                        {row.display_name && row.display_name !== row.username && <div className="hint">{row.display_name}</div>}
                      </td>
                      <td>
                        <Pill tone={row.role === "super_admin" ? "accent" : ""}>{T.adm.roles[row.role] ?? row.role}</Pill>
                      </td>
                      <td>
                        <div className="flex max-w-md flex-wrap gap-1">
                          {row.permissions.map((p) => (
                            <span key={p} className="rounded bg-panel-2 px-1.5 py-0.5 font-mono text-[11px] text-ink-2">
                              {p}
                            </span>
                          ))}
                        </div>
                      </td>
                      <td>
                        <div className="flex flex-wrap gap-1">
                          <Pill tone={row.disabled ? "bad" : "ok"}>{row.disabled ? T.adm.statusDisabled : T.adm.statusActive}</Pill>
                          {row.locked_until && <Pill tone="warn">{T.adm.statusLocked}</Pill>}
                          {row.must_change_password && <Pill tone="warn">{T.adm.statusMustChange}</Pill>}
                        </div>
                        {row.active_sessions > 0 && <div className="hint mt-0.5">{T.adm.sessionsCount(row.active_sessions)}</div>}
                      </td>
                      <td>
                        <div>{row.last_login_at ? ago(row.last_login_at, zh) : T.g.never}</div>
                        {row.last_login_ip && <div className="hint font-mono">{row.last_login_ip}</div>}
                      </td>
                      <td className="text-right">
                        <div className="flex flex-wrap justify-end gap-1.5">
                          <Btn size="sm" onClick={() => openEdit(row)}>
                            {T.adm.edit}
                          </Btn>
                          <Btn size="sm" onClick={() => handleResetPassword(row)}>
                            {T.adm.resetPassword}
                          </Btn>
                          {row.active_sessions > 0 && (
                            <Btn size="sm" onClick={() => handleRevoke(row)}>
                              {T.adm.revokeSessions}
                            </Btn>
                          )}
                          {!isSelf && (
                            <Btn size="sm" onClick={() => handleToggleDisabled(row)}>
                              {row.disabled ? T.adm.enable : T.adm.disable}
                            </Btn>
                          )}
                          {!isSelf && (
                            <Btn size="sm" variant="danger" onClick={() => handleDelete(row)}>
                              {T.g.delete}
                            </Btn>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
                {!list.loading && admins.length === 0 && (
                  <tr>
                    <td colSpan={6} className="py-6 text-center text-ink-3">
                      {T.g.none}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        ) : (
          <div>
            <div className="mb-3 flex flex-wrap gap-2">
              <input
                className="inp w-48"
                placeholder={T.adm.auditFilterActor}
                value={auditActor}
                onChange={(e) => setAuditActor(e.target.value)}
              />
              <input
                className="inp w-48"
                placeholder={T.adm.auditFilterAction}
                value={auditAction}
                onChange={(e) => setAuditAction(e.target.value)}
              />
            </div>
            <div className="overflow-x-auto">
              <table className="tbl w-full text-left">
                <thead>
                  <tr>
                    <th>{T.adm.auditTime}</th>
                    <th>{T.adm.auditActor}</th>
                    <th>{T.adm.auditAction}</th>
                    <th>{T.adm.auditTarget}</th>
                    <th>{T.adm.auditDetail}</th>
                    <th>{T.adm.auditIp}</th>
                  </tr>
                </thead>
                <tbody>
                  {(audit.data?.logs ?? []).map((row) => (
                    <tr key={row.id}>
                      <td className="whitespace-nowrap font-mono text-[12px]">{when(row.ts)}</td>
                      <td>
                        <span className="font-medium">{row.actor_username || "·"}</span>
                        {row.actor_role && <span className="hint ml-1">{T.adm.roles[row.actor_role] ?? row.actor_role}</span>}
                      </td>
                      <td>
                        <code className="text-[12px]">{row.action}</code>
                      </td>
                      <td className="font-mono text-[12px]">{row.target || "·"}</td>
                      <td className="max-w-md truncate text-[12.5px] text-ink-2" title={row.detail}>
                        {row.detail || "·"}
                      </td>
                      <td className="font-mono text-[12px] text-ink-3">{row.ip || "·"}</td>
                    </tr>
                  ))}
                  {!audit.loading && (audit.data?.logs ?? []).length === 0 && (
                    <tr>
                      <td colSpan={6} className="py-6 text-center text-ink-3">
                        {T.g.none}
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </Panel>

      {editing && (
        <Modal
          title={editing === "new" ? T.adm.create : `${T.adm.edit} · ${editing.username}`}
          onClose={() => setEditing(null)}
          footer={
            <>
              <Btn onClick={() => setEditing(null)}>{T.g.cancel}</Btn>
              <Btn variant="primary" onClick={submitForm} disabled={saving || (editing === "new" && !formUsername.trim())}>
                {T.g.save}
              </Btn>
            </>
          }
        >
          <div className="flex flex-col gap-3">
            {editing === "new" && (
              <Field label={T.adm.username} hint={T.lock.usernameHint}>
                <input className="inp w-full" value={formUsername} autoFocus onChange={(e) => setFormUsername(e.target.value)} />
              </Field>
            )}
            <Field label={T.adm.displayName}>
              <input className="inp w-full" value={formDisplay} onChange={(e) => setFormDisplay(e.target.value)} />
            </Field>
            {editing === "new" && (
              <Field label={T.adm.password}>
                <input type="password" className="inp w-full" value={formPassword} onChange={(e) => setFormPassword(e.target.value)} />
              </Field>
            )}
            <Field label={T.adm.role}>
              <select className="inp w-full" value={formRole} onChange={(e) => selectRole(e.target.value)}>
                {ROLE_ORDER.map((r) => (
                  <option key={r} value={r}>
                    {T.adm.roles[r] ?? r}
                  </option>
                ))}
              </select>
            </Field>
            <Field label={T.adm.permissions}>
              <div className="grid grid-cols-1 gap-1.5 rounded-lg border border-line bg-panel-2 p-2.5">
                {allPerms.map((p) => {
                  const checked = formRole === "super_admin" || formPerms.includes(p);
                  return (
                    <label key={p} className="flex cursor-pointer items-center gap-2 text-[13px]">
                      <input
                        type="checkbox"
                        checked={checked}
                        disabled={formRole === "super_admin"}
                        onChange={() => togglePerm(p)}
                      />
                      <span>{T.adm.perms[p] ?? p}</span>
                      <code className="ml-auto text-[11px] text-ink-3">{p}</code>
                    </label>
                  );
                })}
              </div>
            </Field>
            <label className="flex cursor-pointer items-center gap-2 text-[13px]">
              <input type="checkbox" checked={formMustChange} onChange={(e) => setFormMustChange(e.target.checked)} />
              <span>{T.adm.mustChange}</span>
            </label>
          </div>
        </Modal>
      )}
    </>
  );
}
