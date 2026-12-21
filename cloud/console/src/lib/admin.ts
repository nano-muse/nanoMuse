/** Signed-in admin principal and RBAC permission helpers shared across console pages. */

import { createContext, useContext } from "react";
import type { Page } from "./router";
import type { AdminPerm, AdminPrincipalView } from "./types";

export const ALL_PERMS: AdminPerm[] = [
  "analytics.read",
  "users.read",
  "users.write",
  "data.read",
  "announcements.write",
  "system.read",
  "system.write",
  "admins.manage",
];

/** Permission(s) required to open each page (any match grants access; empty means any signed-in admin). */
export const PAGE_PERMISSIONS: Record<Page, AdminPerm[]> = {
  overview: ["analytics.read"],
  live: ["analytics.read"],
  usage: ["analytics.read"],
  platforms: ["analytics.read"],
  cohorts: ["analytics.read"],
  hands: ["analytics.read"],
  quality: ["analytics.read"],
  abuse: ["analytics.read"],
  people: ["users.read"],
  invites: ["users.read"],
  places: ["analytics.read"],
  activity: ["analytics.read"],
  announcements: ["announcements.write", "analytics.read", "system.read"],
  demo: ["analytics.read"],
  data: ["data.read"],
  turns: ["data.read"],
  health: [],
  site: ["analytics.read"],
  models: ["system.read"],
  stats: ["analytics.read"],
  controls: ["system.read"],
  settings: ["system.read"],
  login: ["system.read"],
  admins: ["admins.manage"],
};

export interface AdminContextValue {
  admin: AdminPrincipalView | null;
  can: (perm: AdminPerm) => boolean;
  canPage: (page: Page) => boolean;
}

export const AdminContext = createContext<AdminContextValue>({
  admin: null,
  can: () => true,
  canPage: () => true,
});

export const useAdmin = () => useContext(AdminContext);

export function hasPageAccess(perms: ReadonlySet<string>, page: Page): boolean {
  const req = PAGE_PERMISSIONS[page];
  if (!req || req.length === 0) return true;
  return req.some((p) => perms.has(p));
}
