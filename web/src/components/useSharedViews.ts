import { useEffect, useState } from "react";
import { api } from "../api";
import { useStore } from "../store";
import type { SharedViews } from "../types";

/** Each screen reads a snapshot, never an agent event. Invalidate both on
 * account switches and on reconnect, even if a late request returns first. */
export function useSharedViews() {
  const { state } = useStore();
  const account = state.hub?.account;
  const id = account?.signed_in ? account.account_id : undefined;
  const key = id ? JSON.stringify([account?.base_url, id, account?.signed_in_at]) : "";
  const [snapshot, setSnapshot] = useState<{ key: string; view: SharedViews }>();
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!id) {
      setSnapshot(undefined);
      return;
    }
    let current = true;
    void api.sharedViews().then((view) => {
      if (current) setSnapshot(view.revision && view.account_id === id ? { key, view } : undefined);
    }).catch(() => {
      if (current) setSnapshot(undefined); // The runtime can predate shared views.
    });
    return () => { current = false; };
  }, [id, key, state.sharedVersion, state.connected, tick]);
  return {
    view: snapshot?.key === key ? snapshot.view : undefined,
    refresh: () => setTick((n) => n + 1),
  };
}
