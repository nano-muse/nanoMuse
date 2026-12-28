// The browser can label a downloaded PNG as JPEG based on its .jpg name.
// Correct only the declaration of an existing image draft. The Host still
// decodes the complete image and enforces its type, byte and pixel limits.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const original = `async encodeImage(file) {
				return {
					mediaType: imageMediaType(file.type),
					data: await base64ImageOf(file),`;
const corrected = String.raw`async encodeImage(file) {
				const declared = imageMediaType(file.type);
				const data = await base64ImageOf(file);
				let header = "";
				try {
					header = atob(data.slice(0, 16));
				} catch {
					// Let Host admission report invalid base64 through the normal error path.
				}
				let mediaType = declared;
				if (header.startsWith("\xff\xd8\xff")) mediaType = "image/jpeg";
				else if (header.startsWith("\x89PNG\r\n\x1a\n")) mediaType = "image/png";
				else if (header.startsWith("GIF87a") || header.startsWith("GIF89a")) mediaType = "image/gif";
				else if (header.startsWith("RIFF") && header.slice(8, 12) === "WEBP") mediaType = "image/webp";
				return {
					mediaType,
					data,`;

// The composer owns its toast, while nanoMuse owns the three translations.
const edits = [
  [original, corrected],
  [`keyboard: shell,
						addFiles:`, `keyboard: shell,
						nmImageT: ctx.locale.bind("nanomuse"),
						addFiles:`],
  ["function InputBar({ useSession,", "function InputBar({ nmImageT, useSession,"],
  ["attachmentErrorText(t, error.details.reason, imageLimits)", "attachmentErrorText(t, error.details.reason, imageLimits, nmImageT)"],
  ["function attachmentErrorText(t, reason, limits)", "function attachmentErrorText(t, reason, limits, nmImageT)"],
  [`case "INVALID_IMAGE":
				case "IMAGE_TYPE_MISMATCH": return t("image.unsupportedType");`,
   `case "INVALID_IMAGE_BASE64":
				case "INVALID_IMAGE": return nmImageT?.("cpImageUnreadable") ?? t("image.sendFailed", { reason });
				case "IMAGE_TYPE_MISMATCH": return nmImageT?.("cpImageMismatch") ?? t("image.sendFailed", { reason });
				case "UNSUPPORTED_IMAGE_TYPE": return t("image.unsupportedType");`],
];

export function chatImagesSource(source) {
  for (const [before, after] of edits) {
    const count = source.split(before).length - 1;
    const patched = source.split(after).length - 1;
    if (count + patched !== 1) {
      throw new Error(`Harness chat image handling changed. Review ${before.split("\n")[0]}`);
    }
    if (count) source = source.replace(before, after);
  }
  return source;
}

export function patchChatImages(stage) {
  const root = join(stage, "node_modules", "@deepseek-ai", "dsh-client-ui-conversation");
  const { version } = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
  if (version !== "0.2.0-rc.2") throw new Error(`Review chat images for dsh-client-ui-conversation ${version}.`);
  const path = join(root, "lib", "client.js");
  const source = readFileSync(path, "utf8");
  const next = chatImagesSource(source);
  if (next !== source) writeFileSync(path, next);
}
