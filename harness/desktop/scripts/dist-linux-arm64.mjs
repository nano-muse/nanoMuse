#!/usr/bin/env node
// Build the Linux ARM64 .deb package with our canonical `nanoMuse-Desktop-<version>-linux-arm64.deb`
// filename (avoiding electron-builder's default `${arch}` expansion and shell-quoting pitfalls).
import { execFileSync } from "node:child_process";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const appDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const bin = join(appDir, "node_modules", ".bin", process.platform === "win32" ? "electron-builder.cmd" : "electron-builder");

execFileSync(
  bin,
  [
    "--config",
    "electron-builder.yml",
    "--linux",
    "deb",
    "--arm64",
    "-c.linux.artifactName=nanoMuse-Desktop-${version}-linux-arm64.${ext}",
    "--publish",
    "never",
  ],
  { cwd: appDir, stdio: "inherit" },
);
