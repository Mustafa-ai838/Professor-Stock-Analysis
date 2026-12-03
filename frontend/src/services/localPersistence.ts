export interface LocalRecord<T = unknown> {
  key: string;
  value: T;
  updatedAt: string;
}

export interface BackupHistoryEntry {
  fileName: string;
  createdAt: string;
  recordCount: number;
}

interface StoredRecord extends LocalRecord {
  id: string;
  owner: string;
}

const DATABASE_NAME = "professor-stock-local-data";
const DATABASE_VERSION = 1;
const STORE_NAME = "records";
const LOCAL_STORAGE_PREFIX = "psa_local_data_v1:";

function currentOwner(): string {
  return localStorage.getItem("psa_email")?.trim().toLowerCase() || "guest";
}

function recordId(owner: string, key: string): string {
  return `${owner}:${key}`;
}

function openDatabase(): Promise<IDBDatabase> {
  if (typeof indexedDB === "undefined") {
    return Promise.reject(new Error("IndexedDB is unavailable in this browser."));
  }

  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE_NAME, DATABASE_VERSION);
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains(STORE_NAME)) {
        database.createObjectStore(STORE_NAME, { keyPath: "id" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("Could not open local data storage."));
    request.onblocked = () => reject(new Error("Local data storage is blocked by another open tab."));
  });
}

function readLocalFallback<T>(owner: string, key: string): T | undefined {
  const raw = localStorage.getItem(`${LOCAL_STORAGE_PREFIX}${recordId(owner, key)}`);
  if (!raw) return undefined;
  const stored = JSON.parse(raw) as StoredRecord;
  return stored.value as T;
}

export async function readLocalRecord<T>(key: string): Promise<T | undefined> {
  const owner = currentOwner();
  try {
    const database = await openDatabase();
    try {
      return await new Promise<T | undefined>((resolve, reject) => {
        const transaction = database.transaction(STORE_NAME, "readonly");
        const request = transaction.objectStore(STORE_NAME).get(recordId(owner, key)) as IDBRequest<StoredRecord | undefined>;
        let value: T | undefined;
        request.onsuccess = () => {
          value = request.result?.value as T | undefined;
        };
        request.onerror = () => reject(request.error ?? new Error("Could not read local data."));
        transaction.oncomplete = () => resolve(value);
        transaction.onerror = () => reject(transaction.error ?? new Error("Could not read local data."));
        transaction.onabort = () => reject(transaction.error ?? new Error("Local data read was cancelled."));
      });
    } finally {
      database.close();
    }
  } catch (error) {
    if (error instanceof Error && error.message === "IndexedDB is unavailable in this browser.") {
      return readLocalFallback<T>(owner, key);
    }
    throw error;
  }
}

export async function writeLocalRecord<T>(key: string, value: T): Promise<void> {
  const owner = currentOwner();
  const record: StoredRecord = {
    id: recordId(owner, key),
    owner,
    key,
    value,
    updatedAt: new Date().toISOString(),
  };
  try {
    const database = await openDatabase();
    try {
      await new Promise<void>((resolve, reject) => {
        const transaction = database.transaction(STORE_NAME, "readwrite");
        transaction.objectStore(STORE_NAME).put(record);
        transaction.oncomplete = () => resolve();
        transaction.onerror = () => reject(transaction.error ?? new Error("Could not save local data."));
        transaction.onabort = () => reject(transaction.error ?? new Error("Local data save was cancelled."));
      });
    } finally {
      database.close();
    }
  } catch (error) {
    if (error instanceof Error && error.message === "IndexedDB is unavailable in this browser.") {
      localStorage.setItem(`${LOCAL_STORAGE_PREFIX}${record.id}`, JSON.stringify(record));
      return;
    }
    throw error;
  }
}

export async function deleteLocalRecord(key: string): Promise<void> {
  const owner = currentOwner();
  try {
    const database = await openDatabase();
    try {
      await new Promise<void>((resolve, reject) => {
        const transaction = database.transaction(STORE_NAME, "readwrite");
        transaction.objectStore(STORE_NAME).delete(recordId(owner, key));
        transaction.oncomplete = () => resolve();
        transaction.onerror = () => reject(transaction.error ?? new Error("Could not remove local data."));
        transaction.onabort = () => reject(transaction.error ?? new Error("Local data removal was cancelled."));
      });
    } finally {
      database.close();
    }
  } catch (error) {
    if (error instanceof Error && error.message === "IndexedDB is unavailable in this browser.") {
      localStorage.removeItem(`${LOCAL_STORAGE_PREFIX}${recordId(owner, key)}`);
      return;
    }
    throw error;
  }
}

export async function listLocalRecords(): Promise<LocalRecord[]> {
  const owner = currentOwner();
  try {
    const database = await openDatabase();
    try {
      return await new Promise<LocalRecord[]>((resolve, reject) => {
        const transaction = database.transaction(STORE_NAME, "readonly");
        const request = transaction.objectStore(STORE_NAME).getAll() as IDBRequest<StoredRecord[]>;
        let records: StoredRecord[] = [];
        request.onsuccess = () => {
          records = request.result.filter((record) => record.owner === owner);
        };
        request.onerror = () => reject(request.error ?? new Error("Could not read local data."));
        transaction.oncomplete = () => resolve(records.map(({ key, value, updatedAt }) => ({ key, value, updatedAt })));
        transaction.onerror = () => reject(transaction.error ?? new Error("Could not read local data."));
        transaction.onabort = () => reject(transaction.error ?? new Error("Local data read was cancelled."));
      });
    } finally {
      database.close();
    }
  } catch (error) {
    if (error instanceof Error && error.message === "IndexedDB is unavailable in this browser.") {
      const records: LocalRecord[] = [];
      const prefix = `${LOCAL_STORAGE_PREFIX}${recordId(owner, "")}`;
      for (let index = 0; index < localStorage.length; index += 1) {
        const storageKey = localStorage.key(index);
        if (!storageKey?.startsWith(prefix)) continue;
        const stored = JSON.parse(localStorage.getItem(storageKey) ?? "null") as StoredRecord | null;
        if (stored) records.push({ key: stored.key, value: stored.value, updatedAt: stored.updatedAt });
      }
      return records;
    }
    throw error;
  }
}

export async function saveBackupHistory(entry: BackupHistoryEntry): Promise<void> {
  const existing = (await readLocalRecord<BackupHistoryEntry[]>("backup-history")) ?? [];
  await writeLocalRecord("backup-history", [entry, ...existing].slice(0, 10));
}

export async function getBackupHistory(): Promise<BackupHistoryEntry[]> {
  return (await readLocalRecord<BackupHistoryEntry[]>("backup-history")) ?? [];
}
