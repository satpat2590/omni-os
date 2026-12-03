// The app's storage, all in this browser's IndexedDB: the connection (with its credential), the last
// copy of what it read (for offline use), and the queue of check-ins waiting to be sent.
// Nothing here goes to localStorage, a cookie or a URL.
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

export interface Cached<T> {
  at: string;
  value: T;
}

/** Read through the network, keeping a copy; when the bridge can't be reached, the last copy. */
export async function cachedRead<T>(
  key: string,
  load: () => Promise<T>,
  isOffline: (error: unknown) => boolean,
): Promise<{ value: T; savedAt: string | null }> {
  try {
    const value = await load();
    await kv.set(`cache:${key}`, { at: new Date().toISOString(), value } satisfies Cached<T>);
    return { value, savedAt: null };
  } catch (error) {
    if (!isOffline(error)) throw error;
    const saved = await kv.get<Cached<T>>(`cache:${key}`);
    if (!saved) throw error;
    return { value: saved.value, savedAt: saved.at };
  }
}
