#!/usr/bin/env node
/**
 * Build both halves of dsh-nanomuse into lib/.
 *
 *   host:   src/index.ts, src/cloud.ts -> lib/index.js, lib/cloud.js (ESM for Node;
 *           the harness packages are externals so the running dsh's instances are shared)
 *   client: src/client/index.ts -> lib/client.js in the client module system's
 *           lazy-CJS factory format (see DeepSeek Harness, packages/client/modules):
 *
 *             window.__ModuleLoader__.load({ id: 'dsh-nanomuse', factory: (require) => {
 *               var module = { exports: {} }; var exports = module.exports;
 *               …bundle…
 *               return module.exports; } });
 *
 *           React, Cordis and the shared UI libraries resolve through the injected
 *           require against the page's frozen module table, so they are externals.
 *   types:  tsc emits lib/types/ (the package's .d.ts).
 */
import { build } from 'esbuild'
import { readFileSync } from 'node:fs'
import { rm } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'

const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8'))

/** The page's frozen module table (PLATFORM_MODULES in the harness's web client). */
const PLATFORM_MODULES = [
  'react', 'react/jsx-runtime', 'react-dom', 'react-dom/client', '@deepseek-ai/cordis',
  '@deepseek-ai/dsh-client-store',
  '@deepseek-ai/dsh-client-ui-slots',
  '@deepseek-ai/dsh-client-ui-primitives',
  '@deepseek-ai/dsh-client-ui-dockkit',
]

await rm(new URL('./lib/', import.meta.url), { recursive: true, force: true })

await build({
  entryPoints: ['src/index.ts', 'src/announcements.ts', 'src/admit.ts', 'src/cloud.ts', 'src/cloud-llm.ts', 'src/relay.ts', 'src/reach.ts', 'src/hub.ts', 'src/profile.ts', 'src/actions.ts', 'src/task.ts', 'src/approval-grants.ts', 'src/persistent-turns.ts', 'src/persistent-task-endpoint.ts', 'src/device-conversations.ts', 'src/device-chat.ts', 'src/device-chat-drafts.ts', 'src/work.ts', 'src/sync.ts', 'src/docs-sync.ts', 'src/provider-sync.ts', 'src/rooms.ts', 'src/rooms-tools.ts', 'src/capability-skill.ts', 'src/skills.ts', 'src/skills-policy.ts', 'src/connectors.ts', 'src/connectors-tools.ts', 'src/hands-tools.ts', 'src/images.ts', 'src/desk.ts', 'src/phone-approvals.ts', 'src/avatar-flow.ts', 'src/fences.ts', 'src/video.ts', 'src/motion.ts', 'src/own-clip.ts', 'src/record.ts', 'src/provenance.ts', 'src/relay-proxy.ts', 'src/events.ts', 'src/hands-check.ts', 'src/firstrun.ts', 'src/nudges.ts', 'src/providers.ts', 'src/trajectory.ts', 'src/refusals.ts', 'src/coding.ts', 'src/coding-readers.ts', 'src/coding-runner.ts', 'src/coding-timeline.ts', 'src/coding-protocol.ts', 'src/windows-pwsh-sandbox.ts', 'src/windows-acl-runner.ts', 'src/windows-console-host.ts'],
  outdir: 'lib',
  format: 'esm',
  platform: 'node',
  target: 'node22',
  bundle: true,
  // One copy of hub.ts / profile.ts / relay.ts shared by cloud.js and reach.js, so an
  // `instanceof HubError` in reach sees the class cloud's hub client throws.
  splitting: true,
  chunkNames: 'chunks/[name]-[hash]',
  sourcemap: true,
  packages: 'external',
  // The bundle's own version, baked in: `BUNDLE_VERSION` (cloud.ts) is what the update check
  // compares with the latest release and what the device tells the hub. Left to the
  // environment, nothing set it in the packaged app and every install ran as 0.0.0, so every
  // release read as newer (0.1.41).
  define: { 'process.env.NANOMUSE_VERSION': JSON.stringify(pkg.version) },
  logLevel: 'warning',
})

await build({
  entryPoints: { client: 'src/client/index.ts' },
  outdir: 'lib',
  format: 'cjs',
  platform: 'browser',
  target: 'es2022',
  bundle: true,
  minify: false,
  sourcemap: true,
  external: PLATFORM_MODULES,
  jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"', 'process.env.NANOMUSE_VERSION': JSON.stringify(pkg.version) },
  banner: { js: `window.__ModuleLoader__.load({ id: ${JSON.stringify(pkg.name)}, factory: (require) => {\nvar module = { exports: {} }; var exports = module.exports;` },
  footer: { js: 'return module.exports; } });' },
  logLevel: 'warning',
})

const tsc = spawnSync(process.execPath, ['node_modules/typescript/bin/tsc', '-p', 'tsconfig.json', '--noEmit', 'false', '--emitDeclarationOnly', '--declaration', '--outDir', 'lib/types'], { stdio: 'inherit' })
if (tsc.status !== 0) process.exit(tsc.status ?? 1)
console.log('dsh-nanomuse: lib/index.js lib/cloud.js lib/client.js lib/types/')
