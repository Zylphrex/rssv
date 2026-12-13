// Embed the bundled SQLite database into a JSON module so the Pages Function
// can read it (Cloudflare Workers have no filesystem, and the Pages Functions
// esbuild config does not allow custom binary loaders).
//
// The generated file is gitignored and regenerated on every build.
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const outDir = resolve(root, ".generated");
const outFile = resolve(outDir, "series-assets.json");

const db = await readFile(resolve(root, "data/series.db"));

await mkdir(outDir, { recursive: true });
await writeFile(outFile, JSON.stringify({ db: db.toString("base64") }));
console.log(`wrote ${outFile} (${db.length} bytes embedded)`);
