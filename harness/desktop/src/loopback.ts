// The Host URL always points to 127.0.0.1. A probe of an unrelated temporary port can
// succeed or fail independently, so diagnose only a failed load of the actual window.
export function loopbackBlockedText(zh: boolean): string {
  return zh
    ? "nanoMuse 无法连接到本机服务（127.0.0.1）。请检查代理、VPN 或防火墙是否拦截了本机连接，确认 127.0.0.1 和 localhost 可以直连后，重新打开 nanoMuse。"
    : "nanoMuse cannot reach its local service at 127.0.0.1. Check whether a proxy, VPN or firewall is blocking local connections. Allow direct connections to 127.0.0.1 and localhost, then reopen nanoMuse.";
}

/** Electron can supply a code, an errno or just the Chromium error message. */
export function isLoopbackUnreachable(error: unknown): boolean {
  const failure = error as { code?: unknown; errno?: unknown; message?: unknown; url?: unknown } | null;
  if (typeof failure?.url === "string" && !/^http:\/\/127\.0\.0\.1:\d+\//i.test(failure.url)) return false;
  if (failure?.code != null) return failure.code === "ERR_ADDRESS_UNREACHABLE" || failure.code === -109;
  if (failure?.errno != null) return failure.errno === -109;
  return /^(?:Error: )?(?:net::)?ERR_ADDRESS_UNREACHABLE\b/.test(String(failure?.message ?? error));
}
