// The app's storage, all in this browser's IndexedDB: the connection (with its credential), the last
// copy of what it read (for offline use), and the queue of check-ins waiting to be sent.
// Nothing here goes to localStorage or a URL. Passkey sessions use an HttpOnly cookie the page cannot read.
const NAME = "atma";
const VERSION = 1;
const KV = "kv";
const QUEUE = "queue";

let opening: Promise<IDBDatabase> | null = null;

function open(): Promise<IDBDatabase> {
  if (!opening) {
    opening = new Promise((resolve, reject) => {
      const req = indexedDB.open(NAME, VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(KV)) db.createObjectStore(KV);
        if (!db.objectStoreNames.contains(QUEUE)) db.createObjectStore(QUEUE, { keyPath: "requestId" });
      };
      req.onsuccess = () => {
        req.result.onversionchange = () => {
          req.result.close();
          opening = null;
        };
        resolve(req.result);
      };
      req.onerror = () => {
        opening = null;
        reject(req.error);
      };
    });
  }
  return opening;
}

async function run<T>(store: string, mode: IDBTransactionMode, work: (s: IDBObjectStore) => IDBRequest<T>) {
  const db = await open();
  return new Promise<T>((resolve, reject) => {
    const tx = db.transaction(store, mode);
    const req = work(tx.objectStore(store));
    tx.oncomplete = () => resolve(req.result);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

export const kv = {
  get: <T>(key: string) => run<T | undefined>(KV, "readonly", (s) => s.get(key) as IDBRequest<T | undefined>),
  set: (key: string, value: unknown) => run(KV, "readwrite", (s) => s.put(value, key)).then(() => undefined),
  delete: (key: string) => run(KV, "readwrite", (s) => s.delete(key)).then(() => undefined),
};

export const queueStore = {
  all: <T>() => run<T[]>(QUEUE, "readonly", (s) => s.getAll() as IDBRequest<T[]>),
  put: <T extends { requestId: string }>(item: T) =>
    run(QUEUE, "readwrite", (s) => s.put(item)).then(() => undefined),
  delete: (requestId: string) => run(QUEUE, "readwrite", (s) => s.delete(requestId)).then(() => undefined),
};

/** Forget everything: the credential, the offline copy and any unsent check-ins. */
export async function clearAll(): Promise<void> {
  await run(KV, "readwrite", (s) => s.clear());
  await run(QUEUE, "readwrite", (s) => s.clear());
}

/**
 * Whose data a saved copy or a queued check-in is: the bridge it came from and the user signed in
 * there. Task ids only mean something on their own bridge, so the desktop app, which keeps several
 * hosts, must never show one host's copy or send one host's check-ins to another. A re-pair with
 * the same bridge and user keeps the same scope, so check-ins queued before it are still sent.
 * Percent-encoded, so it never holds the ":" that separates a cache key's parts.
 */
export function hostScope(host: { bridge: string; username?: string | null }): string {
  const bridge = host.bridge.trim().replace(/\/+$/, "").toLowerCase();
  return `${encodeURIComponent(bridge)}~${encodeURIComponent(host.username?.trim() ?? "")}`;
}

function cacheKey(scope: string, key: string): string {
  return `cache:${scope}:${key}`;
}

/**
 * Give every check-in queued before check-ins carried a scope to `scope`, in one transaction, so
 * two readers adopting at once can't write back an item a replay has just sent and deleted.
 */
export async function adoptUnscoped(scope: string): Promise<void> {
  const db = await open();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(QUEUE, "readwrite");
    const req = tx.objectStore(QUEUE).openCursor();
    req.onsuccess = () => {
      const cursor = req.result;
      if (!cursor) return;
      const item = cursor.value as { scope?: string };
      if (item.scope === undefined) cursor.update({ ...item, scope });
      cursor.continue();
    };
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

/** A copy saved before copies were kept per host: `cache:<name>`, with no scope. */
const LEGACY_CACHE_KEY = /^cache:[^:]+$/;

/**
 * Forget one host's offline copy and unsent check-ins, leaving every other host's alone. Copies and
 * check-ins saved before they carried a scope go too, since they can't be told apart.
 */
export async function clearScope(scope: string): Promise<void> {
  const keys = await run<IDBValidKey[]>(KV, "readonly", (s) => s.getAllKeys());
  for (const key of keys) {
    if (typeof key !== "string") continue;
    if (key.startsWith(cacheKey(scope, "")) || LEGACY_CACHE_KEY.test(key)) await kv.delete(key);
  }
  const items = await queueStore.all<{ requestId: string; scope?: string }>();
  for (const item of items) {
    if (item.scope === undefined || item.scope === scope) await queueStore.delete(item.requestId);
  }
}

export interface Cached<T> {
  at: string;
  value: T;
}

/** Save one host's copy of a read, as `cachedRead` would. */
export async function saveCached<T>(scope: string, key: string, value: T): Promise<void> {
  await kv.set(cacheKey(scope, key), { at: new Date().toISOString(), value } satisfies Cached<T>);
}

/** Read through the network, keeping a copy; when the bridge can't be reached, the last copy. */
export async function cachedRead<T>(
  scope: string,
  key: string,
  load: () => Promise<T>,
  isOffline: (error: unknown) => boolean,
): Promise<{ value: T; savedAt: string | null }> {
  try {
    const value = await load();
    await saveCached(scope, key, value);
    return { value, savedAt: null };
  } catch (error) {
    if (!isOffline(error)) throw error;
    const saved = await kv.get<Cached<T>>(cacheKey(scope, key));
    if (!saved) throw error;
    return { value: saved.value, savedAt: saved.at };
  }
}
