import type { Database, SqlJsStatic } from "sql.js";
import assets from "../../.generated/series-assets.json";

function base64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes;
}

let dbPromise: Promise<Database> | null = null;

export async function getDb(): Promise<Database> {
  dbPromise ??= (async () => {
    // sql.js's emscripten glue reads `self.location.href` at module scope when
    // it detects a worker global scope, but Cloudflare Workers have no
    // `location`. Provide a stand-in before the module evaluates.
    if (typeof globalThis.location === "undefined") {
      try {
        globalThis.location = {
          href: "https://cloudflare-workers.invalid/",
        } as unknown as Location;
      } catch {
        try {
          Object.defineProperty(globalThis, "location", {
            value: { href: "https://cloudflare-workers.invalid/" },
            configurable: true,
          });
        } catch {}
      }
    }
    const initSqlJs = (await import("sql.js/dist/sql-asm.js")).default as unknown as (
      config?: { wasmBinary?: ArrayBuffer },
    ) => Promise<SqlJsStatic>;
    const SQL = await initSqlJs();
    return new SQL.Database(base64ToBytes(assets.db));
  })();
  return dbPromise;
}

export function getSeriesFeedUrl(db: Database, seriesGuid: string): string | null {
  const stmt = db.prepare("SELECT enclosure_url FROM series WHERE guid = ?");
  stmt.bind([seriesGuid]);
  const row = stmt.step()
    ? (stmt.getAsObject() as { enclosure_url: string })
    : null;
  stmt.free();
  return row?.enclosure_url ?? null;
}
