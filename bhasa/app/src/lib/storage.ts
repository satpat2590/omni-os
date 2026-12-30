export interface HostConnection {
  bridge: string;
  credential: string;
  connectionId: string;
  name: string;
  permissions: string[];
  auth?: "bearer" | "passkey";
  username?: string;
  displayName?: string;
  source: "bhasa" | "omni-host";
}

const BHASA_DB = "bhasa";
const BHASA_VERSION = 1;
const KV_STORE = "kv";

let openingBhasa: Promise<IDBDatabase> | null = null;

function openBhasaDb(): Promise<IDBDatabase> {
  if (!openingBhasa) {
    openingBhasa = new Promise((resolve, reject) => {
      const req = indexedDB.open(BHASA_DB, BHASA_VERSION);
      req.onupgradeneeded = () => {
        const db = req.result;
        if (!db.objectStoreNames.contains(KV_STORE)) {
          db.createObjectStore(KV_STORE);
        }
      };
      req.onsuccess = () => {
        req.result.onversionchange = () => {
          req.result.close();
          openingBhasa = null;
        };
        resolve(req.result);
      };
      req.onerror = () => {
        openingBhasa = null;
        reject(req.error);
      };
    });
  }
  return openingBhasa;
}

async function runBhasaKv<T>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<T>) {
  const db = await openBhasaDb();
  return new Promise<T>((resolve, reject) => {
    const tx = db.transaction(KV_STORE, mode);
    const req = work(tx.objectStore(KV_STORE));
    tx.oncomplete = () => resolve(req.result);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

// A local import must not be copied to two accounts by racing tabs.
export async function moveEntry(from: string, to: string) {
  const db = await openBhasaDb();
  return new Promise<void>((resolve, reject) => {
    const tx = db.transaction(KV_STORE, "readwrite");
    const store = tx.objectStore(KV_STORE);
    const request = store.get(from);
    request.onsuccess = () => {
      if (request.result === undefined) return;
      store.add(request.result, to);
      store.delete(from);
    };
    tx.oncomplete = () => resolve();
    tx.onabort = () => reject(tx.error);
  });
}

export const bhasaKv = {
  add: (key: string, value: unknown) => runBhasaKv("readwrite", (s) => s.add(value, key)),
  keys: () => runBhasaKv("readonly", (s) => s.getAllKeys()),
  get: <T>(key: string) =>
    runBhasaKv<T | undefined>("readonly", (s) => s.get(key) as IDBRequest<T | undefined>),
  set: (key: string, value: unknown) =>
    runBhasaKv("readwrite", (s) => s.put(value, key)).then(() => undefined),
  delete: (key: string) => runBhasaKv("readwrite", (s) => s.delete(key)).then(() => undefined),
};

export async function clearBhasaStorage(): Promise<void> {
  const db = await openBhasaDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(KV_STORE, "readwrite");
    tx.objectStore(KV_STORE).clear();
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

/**
 * When Bhasa is mounted on the Omni bridge (/domains/bhasa/), Omni's own web app
 * stores its paired connection in the same-origin IndexedDB database "atma" ("kv" -> "connection").
 * Probe indexedDB.databases() first so we never create an empty "atma" database when absent.
 */
export async function readSameOriginOmniConnection(): Promise<HostConnection | null> {
  if (typeof indexedDB === "undefined") return null;
  if (typeof indexedDB.databases === "function") {
    try {
      const dbs = await indexedDB.databases();
      if (!dbs.some((d) => d.name === "atma")) return null;
    } catch {
      return null;
    }
  } else {
    return null;
  }

  return new Promise<HostConnection | null>((resolve) => {
    const req = indexedDB.open("atma");
    req.onerror = () => resolve(null);
    req.onsuccess = () => {
      const db = req.result;
      try {
        if (!db.objectStoreNames.contains("kv")) {
          db.close();
          resolve(null);
          return;
        }
        const tx = db.transaction("kv", "readonly");
        const getReq = tx.objectStore("kv").get("connection");
        getReq.onsuccess = () => {
          const raw = getReq.result as Partial<HostConnection> | undefined;
          db.close();
          if (raw?.bridge && raw.connectionId) {
            resolve({
              bridge: raw.bridge,
              credential: raw.credential ?? "",
              connectionId: raw.connectionId,
              name: raw.name ?? "Omni Host",
              permissions: Array.isArray(raw.permissions) ? raw.permissions : ["read"],
              auth: raw.auth === "passkey" ? "passkey" : "bearer",
              username: raw.username,
              displayName: raw.displayName,
              source: "omni-host",
            });
          } else {
            resolve(null);
          }
        };
        getReq.onerror = () => {
          db.close();
          resolve(null);
        };
      } catch {
        db.close();
        resolve(null);
      }
    };
  });
}
