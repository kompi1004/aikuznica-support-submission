import { cp, mkdir, readFile, writeFile } from "node:fs/promises";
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
for (const file of ["index.html", "styles.css", "app.js", "operator.html", "operator.css", "operator.js", "lib", "fixtures"]) await cp(join(root, file), join(output, file), { recursive: true });
await writeFile(join(output, "config.js"), `window.SUPPORT_CONFIG = Object.freeze(${JSON.stringify({ apiBaseUrl })});\n`, "utf8");
const html = await readFile(join(output, "index.html"), "utf8");
if (!html.includes('src="./app.js"')) throw new Error("Missing application entry point");
process.stdout.write(`Static build ready: ${output}\n`);
