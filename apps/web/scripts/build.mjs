import { cp, mkdir, readFile, readdir, stat, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const output = join(root, "dist");
const apiBaseUrl = process.env.SUPPORT_API_BASE_URL || "";
if (apiBaseUrl) {
  const url = new URL(apiBaseUrl);
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new Error("Public API URL must not contain credentials, query or fragment");
}
await mkdir(output, { recursive: true });
const sources = ["index.html", "styles.css", "app.js", "operator.html", "operator.css", "operator.js", "lib", "fixtures", "assets"];
for (const file of sources) await cp(join(root, file), join(output, file), { recursive: true });
await writeFile(join(output, "config.js"), `window.SUPPORT_CONFIG = Object.freeze(${JSON.stringify({ apiBaseUrl })});\n`, "utf8");
const html = await readFile(join(output, "index.html"), "utf8");
if (!html.includes('src="./app.js"')) throw new Error("Missing application entry point");

// A release uses the same revision for its HTML assets, imported modules and
// fixtures. Browsers must not mix a newly built page with an old cached module.
async function filesUnder(path) {
  if ((await stat(join(root, path))).isFile()) return [path];
  const entries = (await readdir(join(root, path), { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name));
  const files = [];
  for (const entry of entries) files.push(...await filesUnder(join(path, entry.name)));
  return files;
}
const hash = createHash("sha256").update(apiBaseUrl);
const sourceFiles = [];
for (const source of sources) sourceFiles.push(...await filesUnder(source));
for (const file of sourceFiles) hash.update(file.replaceAll("\\", "/")).update(await readFile(join(root, file)));
const revision = hash.digest("hex").slice(0, 12);
for (const file of [...sourceFiles, "config.js"].filter(file => /\.(html|m?js)$/.test(file))) {
  const target = join(output, file);
  const content = await readFile(target, "utf8");
  const versioned = content.replace(/(["'])(\.{1,2}\/[^"'\s?#]+\.(?:css|m?js|json))(?:\?[^"'\s]*)?\1/g,
    (_match, quote, path) => `${quote}${path}?v=${revision}${quote}`);
  await writeFile(target, versioned, "utf8");
}
process.stdout.write(`Static build ready: ${output} (assets: ${revision})\n`);
