// Whether this computer can connect to itself, before the Host starts.
//
// A proxy client that routes every connection (Proxifier; Clash, V2Ray or Surge in TUN mode;
// a game accelerator) or security software can swallow connections to 127.0.0.1. The Host
// binds only 127.0.0.1, so the window then fails to load with Chromium's
// ERR_ADDRESS_UNREACHABLE and the hands' runtime cannot reach the operator over loopback
// (WinError 10051). The shell tests the connection first and explains what is wrong instead
// of showing that error. The runtime's own explanation lives in nanomuse/loopback.py.
//
// Nothing here touches Electron, so `npm test` can run it.

import { connect as tcpConnect, createServer as tcpServer } from "node:net";

/**
 * Whether a TCP connection from this machine to itself on `host` completes: a listener on a
 * free port, a connect to it, both ends seeing each other within `timeoutMs`. False when the
 * connect is refused, fails, times out, or lands somewhere else (a proxy answering in the
 * listener's place).
 */
export function loopbackWorks(host: string, timeoutMs = 3000): Promise<boolean> {
  return new Promise((resolve) => {
    let done = false;
    let accepted = false;
    let connected = false;
    const server = tcpServer();
    let client: ReturnType<typeof tcpConnect> | null = null;
    const finish = (ok: boolean) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      client?.destroy();
      server.close();
      resolve(ok);
    };
    const timer = setTimeout(() => finish(false), timeoutMs);
    server.on("error", () => finish(false));
    server.on("connection", (sock) => {
      sock.destroy();
      accepted = true;
      if (connected) finish(true);
    });
    server.listen(0, host, () => {
      const address = server.address();
      if (!address || typeof address === "string") return finish(false);
      client = tcpConnect({ host, port: address.port });
      client.on("connect", () => {
        connected = true;
        if (accepted) finish(true);
      });
      client.on("error", () => finish(false));
    });
  });
}

/** The explanation shown when 127.0.0.1 does not connect, in the app's language. */
export function loopbackBlockedText(zh: boolean): string {
  return zh
    ? "这台电脑连不上它自己：到 127.0.0.1 的本机连接一直完成不了，nanoMuse 的窗口因此无法连接到它的后台。多半是某个把所有连接都接管的代理客户端（Proxifier，或 Clash / V2Ray / Surge 等开着 TUN 模式、游戏加速器）或者安全软件在拦截。请让 127.0.0.1 和 localhost 直连（Proxifier：Profile → Proxification Rules → Localhost 设为 Direct；Clash：关闭 TUN 模式或把 127.0.0.1 加入绕过列表），或把 nanoMuse 加入它的例外，然后重新打开 nanoMuse。"
    : "This computer cannot connect to itself: a connection to 127.0.0.1 never completes, so nanoMuse's window cannot reach its host. Most often a proxy client that routes every connection (Proxifier; Clash, V2Ray or Surge in TUN mode; a game accelerator) or security software is intercepting loopback connections. Make 127.0.0.1 and localhost connect directly (Proxifier: Profile → Proxification Rules → Localhost → Direct; Clash: turn TUN mode off or exclude 127.0.0.1), or add nanoMuse to its exceptions, then open nanoMuse again.";
}

/** Whether a window load failed because 127.0.0.1 is unreachable, not because the Host is gone. */
export function isLoopbackUnreachable(error: unknown): boolean {
  const text = String((error as { message?: unknown } | null)?.message ?? error);
  return /ERR_ADDRESS_UNREACHABLE/.test(text);
}
