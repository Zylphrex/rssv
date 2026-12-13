import initSqlJs from "sql.js";
import type { Database, SqlJsStatic } from "sql.js";
import wasmUrl from "sql.js/dist/sql-wasm-browser.wasm?url";
import type {
  Channel,
  PaginatedResult,
  Series,
  SeriesRequest,
  WorkerRequest,
} from "./types";

const sqlReady = initSqlJs({
  locateFile: () => wasmUrl,
}) as Promise<SqlJsStatic>;

let db: Database | null = null;

type Handler = (payload: any, db: Database) => unknown | Promise<unknown>;
const handlers = new Map<string, Handler>();

export function handle(type: string, handler: Handler) {
  handlers.set(type, handler);
}

handle("channels", (_, db) => {
  const stmt = db.prepare(
    "SELECT guid, title, thumbnail FROM channels ORDER BY title",
  );
  const channels: Channel[] = [];
  while (stmt.step()) channels.push(stmt.getAsObject() as Channel);
  stmt.free();
  return channels;
});

handle("channel", (payload, db) => {
  const { channelGuid } = payload as { channelGuid: string };
  const stmt = db.prepare(
    "SELECT guid, title, thumbnail FROM channels WHERE guid = ?",
  );
  stmt.bind([channelGuid]);
  const channel = stmt.step() ? (stmt.getAsObject() as Channel) : null;
  stmt.free();
  return channel;
});

handle("series", (payload, db) => {
  const { channelGuid, page, pageSize, search } = payload as SeriesRequest;
  const offset = (page - 1) * pageSize;
  const term = search?.trim();
  const pattern = term ? `%${term}%` : null;

  const countStmt = db.prepare(
    `SELECT COUNT(*) AS total
     FROM channel_series cs
     JOIN series s ON s.guid = cs.series_guid
     WHERE cs.channel_guid = ?
       ${pattern ? "AND s.title LIKE ?" : ""}`,
  );
  if (pattern) countStmt.bind([channelGuid, pattern]);
  else countStmt.bind([channelGuid]);
  const { total } = countStmt.step()
    ? (countStmt.getAsObject() as { total: number })
    : { total: 0 };
  countStmt.free();

  const stmt = db.prepare(
    `SELECT s.guid, s.title, s.thumbnail, s.pub_date
     FROM series s
     JOIN channel_series cs ON cs.series_guid = s.guid
     WHERE cs.channel_guid = ?
       ${pattern ? "AND s.title LIKE ?" : ""}
     ORDER BY cs.series_index
     LIMIT ? OFFSET ?`,
  );
  if (pattern) stmt.bind([channelGuid, pattern, pageSize, offset]);
  else stmt.bind([channelGuid, pageSize, offset]);
  const items: Series[] = [];
  while (stmt.step()) items.push(stmt.getAsObject() as Series);
  stmt.free();

  const result: PaginatedResult<Series> = { items, total };
  return result;
});

handle("seriesChannel", (payload, db) => {
  const { seriesGuid } = payload as { seriesGuid: string };
  const stmt = db.prepare(
    `SELECT c.guid, c.title, c.thumbnail
     FROM channels c
     JOIN channel_series cs ON cs.channel_guid = c.guid
     WHERE cs.series_guid = ?
     ORDER BY c.title
     LIMIT 1`,
  );
  stmt.bind([seriesGuid]);
  const channel = stmt.step() ? (stmt.getAsObject() as Channel) : null;
  stmt.free();
  return channel;
});

handle("seriesDetail", (payload, db) => {
  const { seriesGuid } = payload as { seriesGuid: string };
  const stmt = db.prepare(
    "SELECT guid, title, thumbnail, pub_date FROM series WHERE guid = ?",
  );
  stmt.bind([seriesGuid]);
  const series = stmt.step() ? (stmt.getAsObject() as Series) : null;
  stmt.free();
  return series;
});

async function run(request: WorkerRequest) {
  try {
    if (request.type === "init") {
      const SQL = await sqlReady;
      db = new SQL.Database(
        new Uint8Array((request.payload as { db: ArrayBuffer }).db),
      );
      post(request.id, { status: "success", result: "databases loaded" });
      return;
    }
    if (!db) throw new Error("database not initialized");
    const handler = handlers.get(request.type);
    if (!handler)
      throw new Error(`no handler for message type: ${request.type}`);
    post(request.id, {
      status: "success",
      result: await handler(request.payload, db),
    });
  } catch (error) {
    post(request.id, {
      status: "error",
      message: error instanceof Error ? error.message : String(error),
    });
  }
}

function post(
  id: number,
  response:
    | { status: "success"; result?: unknown }
    | { status: "error"; message: string },
) {
  self.postMessage({ id, ...response });
}

self.addEventListener("message", (e: MessageEvent<WorkerRequest>) => {
  void run(e.data);
});
