import type { WorkerRequest, WorkerResponse } from "./types";

const worker = new Worker(new URL("./db.worker.ts", import.meta.url), {
  type: "module",
});

let nextId = 0;
const pending = new Map<
  number,
  { resolve: (result: unknown) => void; reject: (error: Error) => void }
>();

worker.onmessage = (e: MessageEvent<WorkerResponse>) => {
  const { id, status } = e.data;
  const entry = pending.get(id);
  if (!entry) return;
  pending.delete(id);
  if (status === "error") entry.reject(new Error(e.data.message));
  else entry.resolve(e.data.result);
};

function send(request: WorkerRequest, transfer?: Transferable[]) {
  return new Promise<unknown>((resolve, reject) => {
    pending.set(request.id, { resolve, reject });
    worker.postMessage(request, transfer ?? []);
  });
}

function request(type: string, payload?: unknown, transfer?: Transferable[]) {
  return send({ id: ++nextId, type, payload }, transfer);
}

let initPromise: Promise<unknown> | null = null;

export function initDb() {
  initPromise ??= (async () => {
    const db = await fetch("/series.db");
    const buffer = await db.arrayBuffer();
    return request("init", { db: buffer }, [buffer]);
  })();
  return initPromise;
}

export function run<T = unknown>(type: string, payload?: unknown) {
  return request(type, payload) as Promise<T>;
}
