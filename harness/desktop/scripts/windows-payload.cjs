// Check what actually reaches the Windows installation, not just win-unpacked.
// The installer runs the generated instructions before registering or launching the app.
const { createHash } = require("node:crypto");
const { readFileSync, readdirSync, writeFileSync } = require("node:fs");
const { join, relative, sep } = require("node:path");

module.exports = function windowsPayload({ electronPlatformName, appOutDir, outDir, targets }) {
  if (electronPlatformName !== "win32" || !targets.some((target) => target.name === "nsis")) return;
  const resources = join(appOutDir, "resources");
  const { HOST_FILES } = require("../out/windows-install.js");
  const critical = [
    "app.asar",
    ...HOST_FILES,
    "runtime/nanomuse.exe",
    "runtime/_internal/base_library.zip",
  ];
  const lines = [];
  for (const name of critical) {
    const content = readFileSync(join(resources, name));
    if (!content.length) throw new Error(`Empty Windows component: ${name}`);
    const hash = createHash("sha256").update(content).digest("hex").toUpperCase();
    lines.push(`\${StdUtils.HashFile} $R0 "SHA2-256" "$INSTDIR\\resources\\${name.replaceAll("/", "\\")}"`,
      `StrCmp $R0 "${hash}" 0 nmIncomplete`);
  }
  // Do not read tens of thousands of JS files on every startup. NSIS checks their
  // presence once at installation, with hashes above for the startup entry points.
  function inventory(dir) {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const file = join(dir, entry.name);
      if (entry.isDirectory()) inventory(file);
      else {
        const name = relative(appOutDir, file).split(sep).join("\\");
        if (!entry.isFile() || /["$\r\n]/.test(name)) throw new Error(`Unsupported Windows resource: ${name}`);
        lines.push(`IfFileExists "$INSTDIR\\${name}" 0 nmIncomplete`);
      }
    }
  }
  inventory(appOutDir);
  const manifest = join(outDir, "windows-payload.nsh");
  writeFileSync(manifest, lines.join("\n") + "\n");
  console.log(`Windows installer: ${lines.length - 2 * critical.length} files, ${critical.length} hashes in ${manifest}`);
};
