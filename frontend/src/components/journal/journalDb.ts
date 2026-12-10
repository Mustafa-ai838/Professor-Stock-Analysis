import {
  DEFAULT_CAPITAL,
  DEFAULT_RISK_PERCENT,
  INITIAL_LIBRARY_TOPICS,
  INITIAL_LIST_SEEDS,
} from "./journalEngine.ts";
import type {
  JournalLibraryResource,
  JournalLibraryTopic,
  JournalListName,
  JournalListOption,
  JournalLists,
  JournalMistakeRecord,
  JournalSettings,
  JournalTradeInput,
  JournalTradeRecord,
} from "./journalTypes.ts";

const DB_NAME = "ProfessorTradingJournalPrivateDB";
const DB_VERSION = 1;
const LS_FALLBACK_KEY = "psa_private_trading_journal_v1";

interface ChartImageRecord {
  id: string;
  blob: Blob;
  mime_type: string;
  file_name: string;
  created_at: string;
}

export interface FullJournalSnapshot {
  settings: JournalSettings;
  lists: JournalLists;
  trades: JournalTradeRecord[];
  mistakes: JournalMistakeRecord[];
  topics: JournalLibraryTopic[];
  resources: JournalLibraryResource[];
  storageMode: "indexeddb" | "localstorage";
}

function nowIso(): string {
  return new Date().toISOString();
}

function hasIndexedDB(): boolean {
  try {
    return typeof window !== "undefined" && typeof window.indexedDB !== "undefined";
  } catch {
    return false;
  }
}

let dbPromise: Promise<IDBDatabase> | null = null;
let initDonePromise: Promise<void> | null = null;

function openDb(): Promise<IDBDatabase> {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve, reject) => {
    const req = window.indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains("settings")) {
        db.createObjectStore("settings", { keyPath: "key" });
      }
      if (!db.objectStoreNames.contains("lists")) {
        db.createObjectStore("lists", { keyPath: "id", autoIncrement: true });
      }
      if (!db.objectStoreNames.contains("trades")) {
        db.createObjectStore("trades", { keyPath: "id", autoIncrement: true });
      }
      if (!db.objectStoreNames.contains("mistakes")) {
        db.createObjectStore("mistakes", { keyPath: "id", autoIncrement: true });
      }
      if (!db.objectStoreNames.contains("library_topics")) {
        db.createObjectStore("library_topics", { keyPath: "id", autoIncrement: true });
      }
      if (!db.objectStoreNames.contains("library_resources")) {
        db.createObjectStore("library_resources", { keyPath: "id", autoIncrement: true });
      }
      if (!db.objectStoreNames.contains("chart_images")) {
        db.createObjectStore("chart_images", { keyPath: "id" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error("IndexedDB open failed"));
  });
  return dbPromise;
}

function txRun<T>(
  db: IDBDatabase,
  stores: string[],
  mode: IDBTransactionMode,
  fn: (tx: IDBTransaction) => Promise<T> | IDBRequest<T>,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(stores, mode);
    let result: T | undefined;
    let settled = false;
    tx.oncomplete = () => {
      if (!settled) resolve(result as T);
    };
    tx.onerror = () => {
      settled = true;
      reject(tx.error ?? new Error("IndexedDB transaction failed"));
    };
    tx.onabort = () => {
      settled = true;
      reject(tx.error ?? new Error("IndexedDB transaction aborted"));
    };
    Promise.resolve(fn(tx))
      .then((res) => {
        if (res && typeof (res as IDBRequest<T>).onsuccess !== "undefined") {
          const req = res as IDBRequest<T>;
          req.onsuccess = () => {
            result = req.result;
          };
        } else {
          result = res as T;
        }
      })
      .catch((err) => {
        settled = true;
        try {
          tx.abort();
        } catch {
          // ignore
        }
        reject(err);
      });
  });
}

function reqPromise<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error("IndexedDB request error"));
  });
}

function groupLists(rows: JournalListOption[]): JournalLists {
  const grouped: JournalLists = {
    trading_style: [],
    reason_enter: [],
    reason_exit: [],
    last_remark: [],
  };
  const sorted = [...rows].sort((a, b) => a.sort_order - b.sort_order || a.id - b.id);
  for (const r of sorted) {
    if (r.list_name in grouped) {
      grouped[r.list_name].push(r);
    }
  }
  return grouped;
}

// LocalStorage fallback only if IndexedDB is blocked in browser
function readLsState(): {
  settings: JournalSettings;
  listRows: JournalListOption[];
  trades: JournalTradeRecord[];
  mistakes: JournalMistakeRecord[];
  topics: JournalLibraryTopic[];
  resources: JournalLibraryResource[];
  images: Record<string, { dataUrl: string; mime_type: string; file_name: string }>;
  nextId: number;
} {
  try {
    const raw = localStorage.getItem(LS_FALLBACK_KEY);
    if (raw) return JSON.parse(raw);
  } catch {
    // ignore
  }
  let idSeq = 1;
  const listRows: JournalListOption[] = [];
  (Object.keys(INITIAL_LIST_SEEDS) as JournalListName[]).forEach((ln) => {
    INITIAL_LIST_SEEDS[ln].forEach((val, idx) => {
      listRows.push({ id: idSeq++, list_name: ln, value: val, sort_order: idx, is_active: true });
    });
  });
  const topics: JournalLibraryTopic[] = INITIAL_LIBRARY_TOPICS.map((t, idx) => ({
    id: idSeq++,
    topic: t,
    folder_link: null,
    note: null,
    sort_order: idx,
    is_archived: false,
  }));
  const init = {
    settings: {
      capital: DEFAULT_CAPITAL,
      risk_percent: DEFAULT_RISK_PERCENT,
      fixed_risk_rs: null,
      updated_at: nowIso(),
    },
    listRows,
    trades: [],
    mistakes: [],
    topics,
    resources: [],
    images: {},
    nextId: idSeq,
  };
  try {
    localStorage.setItem(LS_FALLBACK_KEY, JSON.stringify(init));
  } catch {
    // ignore
  }
  return init;
}

function writeLsState(state: ReturnType<typeof readLsState>): void {
  localStorage.setItem(LS_FALLBACK_KEY, JSON.stringify(state));
}

async function ensureSeeded(): Promise<void> {
  if (!hasIndexedDB()) {
    readLsState();
    return;
  }
  if (initDonePromise) return initDonePromise;
  initDonePromise = (async () => {
    const db = await openDb();
    await txRun(
      db,
      ["settings", "lists", "library_topics"],
      "readwrite",
      async (tx) => {
        const sStore = tx.objectStore("settings");
        const existingSettings = await reqPromise(sStore.get("default"));
        if (!existingSettings) {
          await reqPromise(
            sStore.put({
              key: "default",
              capital: DEFAULT_CAPITAL,
              risk_percent: DEFAULT_RISK_PERCENT,
              fixed_risk_rs: null,
              updated_at: nowIso(),
            }),
          );
        }

        const lStore = tx.objectStore("lists");
        const existingLists = await reqPromise(lStore.getAll());
        if (existingLists.length === 0) {
          for (const ln of Object.keys(INITIAL_LIST_SEEDS) as JournalListName[]) {
            INITIAL_LIST_SEEDS[ln].forEach((val, idx) => {
              lStore.add({
                list_name: ln,
                value: val,
                sort_order: idx,
                is_active: true,
              });
            });
          }
        }

        const tpStore = tx.objectStore("library_topics");
        const existingTopics = await reqPromise(tpStore.getAll());
        if (existingTopics.length === 0) {
          INITIAL_LIBRARY_TOPICS.forEach((tp, idx) => {
            tpStore.add({
              topic: tp,
              folder_link: null,
              note: null,
              sort_order: idx,
              is_archived: false,
            });
          });
        }
      },
    );
  })();
  try {
    await initDonePromise;
  } catch (err) {
    initDonePromise = null;
    throw err;
  }
}

export const journalDb = {
  async loadAll(): Promise<FullJournalSnapshot> {
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      return {
        settings: ls.settings,
        lists: groupLists(ls.listRows),
        trades: ls.trades,
        mistakes: ls.mistakes,
        topics: [...ls.topics].sort((a, b) => a.sort_order - b.sort_order || a.id - b.id),
        resources: ls.resources,
        storageMode: "localstorage",
      };
    }
    const db = await openDb();
    return txRun(
      db,
      ["settings", "lists", "trades", "mistakes", "library_topics", "library_resources"],
      "readonly",
      async (tx) => {
        const [sRow, lRows, tRows, mRows, tpRows, rRows] = await Promise.all([
          reqPromise(tx.objectStore("settings").get("default")),
          reqPromise(tx.objectStore("lists").getAll()),
          reqPromise(tx.objectStore("trades").getAll()),
          reqPromise(tx.objectStore("mistakes").getAll()),
          reqPromise(tx.objectStore("library_topics").getAll()),
          reqPromise(tx.objectStore("library_resources").getAll()),
        ]);
        const settings: JournalSettings = sRow
          ? {
              capital: Number(sRow.capital) || DEFAULT_CAPITAL,
              risk_percent: Number(sRow.risk_percent) || DEFAULT_RISK_PERCENT,
              fixed_risk_rs: sRow.fixed_risk_rs ?? null,
              updated_at: sRow.updated_at ?? null,
            }
          : { capital: DEFAULT_CAPITAL, risk_percent: DEFAULT_RISK_PERCENT, fixed_risk_rs: null, updated_at: null };

        return {
          settings,
          lists: groupLists(lRows as JournalListOption[]),
          trades: (tRows as JournalTradeRecord[]).sort((a, b) => b.trade_no - a.trade_no),
          mistakes: (mRows as JournalMistakeRecord[]).sort((a, b) => b.sr_no - a.sr_no),
          topics: (tpRows as JournalLibraryTopic[]).sort((a, b) => a.sort_order - b.sort_order || a.id - b.id),
          resources: rRows as JournalLibraryResource[],
          storageMode: "indexeddb",
        };
      },
    );
  },

  async saveSettings(next: Omit<JournalSettings, "updated_at">): Promise<JournalSettings> {
    await ensureSeeded();
    const row: JournalSettings = {
      capital: next.capital,
      risk_percent: next.risk_percent,
      fixed_risk_rs: next.fixed_risk_rs,
      updated_at: nowIso(),
    };
    if (!hasIndexedDB()) {
      const ls = readLsState();
      ls.settings = row;
      writeLsState(ls);
      return row;
    }
    const db = await openDb();
    await txRun(db, ["settings"], "readwrite", (tx) =>
      tx.objectStore("settings").put({ key: "default", ...row }),
    );
    return row;
  },

  async createTrade(input: JournalTradeInput): Promise<JournalTradeRecord> {
    await ensureSeeded();
    const ts = nowIso();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      const maxNo = ls.trades.reduce((m, t) => Math.max(m, t.trade_no), 0);
      const rec: JournalTradeRecord = {
        ...input,
        id: ls.nextId++,
        trade_no: maxNo + 1,
        created_at: ts,
        updated_at: ts,
      };
      ls.trades.push(rec);
      writeLsState(ls);
      return rec;
    }
    const db = await openDb();
    return txRun(db, ["trades"], "readwrite", async (tx) => {
      const store = tx.objectStore("trades");
      const all = (await reqPromise(store.getAll())) as JournalTradeRecord[];
      const maxNo = all.reduce((m, t) => Math.max(m, t.trade_no), 0);
      const payload = {
        ...input,
        trade_no: maxNo + 1,
        created_at: ts,
        updated_at: ts,
      };
      const newId = (await reqPromise(store.add(payload))) as number;
      return { ...payload, id: newId };
    });
  },

  async updateTrade(id: number, patch: Partial<JournalTradeInput>): Promise<JournalTradeRecord> {
    await ensureSeeded();
    const ts = nowIso();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      const idx = ls.trades.findIndex((t) => t.id === id);
      if (idx < 0) throw new Error("Trade not found.");
      ls.trades[idx] = { ...ls.trades[idx], ...patch, updated_at: ts };
      writeLsState(ls);
      return ls.trades[idx];
    }
    const db = await openDb();
    return txRun(db, ["trades"], "readwrite", async (tx) => {
      const store = tx.objectStore("trades");
      const existing = (await reqPromise(store.get(id))) as JournalTradeRecord | undefined;
      if (!existing) throw new Error("Trade not found.");
      const updated: JournalTradeRecord = { ...existing, ...patch, id, updated_at: ts };
      await reqPromise(store.put(updated));
      return updated;
    });
  },

  async deleteTrade(id: number): Promise<void> {
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      ls.trades = ls.trades.filter((t) => t.id !== id);
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["trades"], "readwrite", (tx) => tx.objectStore("trades").delete(id));
  },

  async createMistake(payload: { trade_no: number | null; mistake: string; learning: string }): Promise<JournalMistakeRecord> {
    await ensureSeeded();
    const ts = nowIso();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      const maxSr = ls.mistakes.reduce((m, r) => Math.max(m, r.sr_no), 0);
      const rec: JournalMistakeRecord = {
        id: ls.nextId++,
        sr_no: maxSr + 1,
        trade_no: payload.trade_no,
        mistake: payload.mistake,
        learning: payload.learning,
        created_at: ts,
      };
      ls.mistakes.push(rec);
      writeLsState(ls);
      return rec;
    }
    const db = await openDb();
    return txRun(db, ["mistakes"], "readwrite", async (tx) => {
      const store = tx.objectStore("mistakes");
      const all = (await reqPromise(store.getAll())) as JournalMistakeRecord[];
      const maxSr = all.reduce((m, r) => Math.max(m, r.sr_no), 0);
      const rec = {
        sr_no: maxSr + 1,
        trade_no: payload.trade_no,
        mistake: payload.mistake,
        learning: payload.learning,
        created_at: ts,
      };
      const id = (await reqPromise(store.add(rec))) as number;
      return { ...rec, id };
    });
  },

  async updateMistake(id: number, patch: { trade_no?: number | null; mistake?: string; learning?: string }): Promise<void> {
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      const idx = ls.mistakes.findIndex((m) => m.id === id);
      if (idx < 0) throw new Error("Mistake not found.");
      ls.mistakes[idx] = { ...ls.mistakes[idx], ...patch };
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["mistakes"], "readwrite", async (tx) => {
      const store = tx.objectStore("mistakes");
      const cur = (await reqPromise(store.get(id))) as JournalMistakeRecord | undefined;
      if (!cur) throw new Error("Mistake not found.");
      await reqPromise(store.put({ ...cur, ...patch, id }));
    });
  },

  async deleteMistake(id: number): Promise<void> {
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      ls.mistakes = ls.mistakes.filter((m) => m.id !== id);
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["mistakes"], "readwrite", (tx) => tx.objectStore("mistakes").delete(id));
  },

  async addListOption(list_name: JournalListName, value: string): Promise<JournalListOption> {
    await ensureSeeded();
    const clean = value.trim();
    if (!clean) throw new Error("Option label cannot be empty.");
    if (!hasIndexedDB()) {
      const ls = readLsState();
      const same = ls.listRows.find(
        (x) => x.list_name === list_name && x.value.toLowerCase() === clean.toLowerCase(),
      );
      if (same) {
        same.is_active = true;
        writeLsState(ls);
        return same;
      }
      const maxOrder = ls.listRows
        .filter((x) => x.list_name === list_name)
        .reduce((m, x) => Math.max(m, x.sort_order), -1);
      const created: JournalListOption = {
        id: ls.nextId++,
        list_name,
        value: clean,
        sort_order: maxOrder + 1,
        is_active: true,
      };
      ls.listRows.push(created);
      writeLsState(ls);
      return created;
    }
    const db = await openDb();
    return txRun(db, ["lists"], "readwrite", async (tx) => {
      const store = tx.objectStore("lists");
      const all = (await reqPromise(store.getAll())) as JournalListOption[];
      const same = all.find(
        (x) => x.list_name === list_name && x.value.toLowerCase() === clean.toLowerCase(),
      );
      if (same) {
        const reactivated = { ...same, is_active: true };
        await reqPromise(store.put(reactivated));
        return reactivated;
      }
      const maxOrder = all
        .filter((x) => x.list_name === list_name)
        .reduce((m, x) => Math.max(m, x.sort_order), -1);
      const item = { list_name, value: clean, sort_order: maxOrder + 1, is_active: true };
      const id = (await reqPromise(store.add(item))) as number;
      return { ...item, id };
    });
  },

  async updateListOption(id: number, patch: { value?: string; is_active?: boolean; sort_order?: number }): Promise<void> {
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      const row = ls.listRows.find((x) => x.id === id);
      if (!row) throw new Error("List option not found.");
      if (patch.value !== undefined) {
        const clean = patch.value.trim();
        if (!clean) throw new Error("Option name cannot be empty.");
        const dup = ls.listRows.find(
          (x) => x.id !== id && x.list_name === row.list_name && x.value.toLowerCase() === clean.toLowerCase(),
        );
        if (dup) throw new Error(`'${clean}' already exists in this list.`);
        row.value = clean;
      }
      if (patch.is_active !== undefined) row.is_active = patch.is_active;
      if (patch.sort_order !== undefined) row.sort_order = patch.sort_order;
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["lists"], "readwrite", async (tx) => {
      const store = tx.objectStore("lists");
      const all = (await reqPromise(store.getAll())) as JournalListOption[];
      const row = all.find((x) => x.id === id);
      if (!row) throw new Error("List option not found.");
      const next = { ...row };
      if (patch.value !== undefined) {
        const clean = patch.value.trim();
        if (!clean) throw new Error("Option name cannot be empty.");
        const dup = all.find(
          (x) => x.id !== id && x.list_name === row.list_name && x.value.toLowerCase() === clean.toLowerCase(),
        );
        if (dup) throw new Error(`'${clean}' already exists in this list.`);
        next.value = clean;
      }
      if (patch.is_active !== undefined) next.is_active = patch.is_active;
      if (patch.sort_order !== undefined) next.sort_order = patch.sort_order;
      await reqPromise(store.put(next));
    });
  },

  async reorderList(list_name: JournalListName, orderedIds: number[]): Promise<void> {
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      orderedIds.forEach((id, idx) => {
        const row = ls.listRows.find((x) => x.id === id && x.list_name === list_name);
        if (row) row.sort_order = idx;
      });
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["lists"], "readwrite", async (tx) => {
      const store = tx.objectStore("lists");
      const all = (await reqPromise(store.getAll())) as JournalListOption[];
      for (let i = 0; i < orderedIds.length; i++) {
        const row = all.find((x) => x.id === orderedIds[i] && x.list_name === list_name);
        if (row) {
          await reqPromise(store.put({ ...row, sort_order: i }));
        }
      }
    });
  },

  async deleteListOption(id: number): Promise<void> {
    await ensureSeeded();
    const snap = await journalDb.loadAll();
    const target = Object.values(snap.lists).flat().find((x) => x.id === id);
    if (!target) throw new Error("Option not found.");
    const used = snap.trades.some((t) => {
      if (target.list_name === "trading_style") return t.trading_style === target.value;
      if (target.list_name === "reason_enter") return t.reason_enter === target.value;
      if (target.list_name === "reason_exit") return t.reason_exit === target.value;
      if (target.list_name === "last_remark") return t.last_remark === target.value;
      return false;
    });
    if (used) {
      throw new Error(`'${target.value}' is used by an existing trade. Use Hide instead so historical trades retain their text.`);
    }
    if (!hasIndexedDB()) {
      const ls = readLsState();
      ls.listRows = ls.listRows.filter((x) => x.id !== id);
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["lists"], "readwrite", (tx) => tx.objectStore("lists").delete(id));
  },

  async saveTopic(topicInput: { id?: number; topic: string; folder_link: string | null; note: string | null; is_archived?: boolean }): Promise<void> {
    await ensureSeeded();
    const clean = topicInput.topic.trim();
    if (!clean) throw new Error("Topic name is required.");
    if (!hasIndexedDB()) {
      const ls = readLsState();
      if (topicInput.id) {
        const cur = ls.topics.find((t) => t.id === topicInput.id);
        if (!cur) throw new Error("Topic not found.");
        cur.topic = clean;
        cur.folder_link = topicInput.folder_link;
        cur.note = topicInput.note;
        if (topicInput.is_archived !== undefined) cur.is_archived = topicInput.is_archived;
      } else {
        const maxOrder = ls.topics.reduce((m, t) => Math.max(m, t.sort_order), -1);
        ls.topics.push({
          id: ls.nextId++,
          topic: clean,
          folder_link: topicInput.folder_link,
          note: topicInput.note,
          sort_order: maxOrder + 1,
          is_archived: false,
        });
      }
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["library_topics"], "readwrite", async (tx) => {
      const store = tx.objectStore("library_topics");
      const all = (await reqPromise(store.getAll())) as JournalLibraryTopic[];
      if (topicInput.id) {
        const cur = all.find((t) => t.id === topicInput.id);
        if (!cur) throw new Error("Topic not found.");
        await reqPromise(store.put({
          ...cur,
          topic: clean,
          folder_link: topicInput.folder_link,
          note: topicInput.note,
          is_archived: topicInput.is_archived ?? cur.is_archived,
        }));
      } else {
        const dup = all.find((t) => t.topic.toLowerCase() === clean.toLowerCase());
        if (dup) throw new Error(`Topic '${clean}' already exists.`);
        const maxOrder = all.reduce((m, t) => Math.max(m, t.sort_order), -1);
        await reqPromise(store.add({
          topic: clean,
          folder_link: topicInput.folder_link,
          note: topicInput.note,
          sort_order: maxOrder + 1,
          is_archived: false,
        }));
      }
    });
  },

  async deleteTopic(id: number): Promise<void> {
    await ensureSeeded();
    const snap = await journalDb.loadAll();
    const tp = snap.topics.find((x) => x.id === id);
    if (!tp) throw new Error("Topic not found.");
    const used = snap.resources.some((r) => r.topic.toLowerCase() === tp.topic.toLowerCase());
    if (used) throw new Error(`Cannot delete '${tp.topic}' while resources belong to it.`);
    if (!hasIndexedDB()) {
      const ls = readLsState();
      ls.topics = ls.topics.filter((t) => t.id !== id);
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["library_topics"], "readwrite", (tx) => tx.objectStore("library_topics").delete(id));
  },

  async saveResource(input: {
    id?: number;
    file_name: string;
    topic: string;
    key_point: string;
    priority: string;
    last_read: string | null;
    file_link: string | null;
    notes: string | null;
    is_archived?: boolean;
  }): Promise<void> {
    await ensureSeeded();
    const ts = nowIso();
    const cleanName = input.file_name.trim();
    if (!cleanName) throw new Error("Resource name is required.");
    if (!hasIndexedDB()) {
      const ls = readLsState();
      if (input.id) {
        const cur = ls.resources.find((r) => r.id === input.id);
        if (!cur) throw new Error("Resource not found.");
        Object.assign(cur, { ...input, file_name: cleanName, updated_at: ts });
      } else {
        ls.resources.push({
          id: ls.nextId++,
          file_name: cleanName,
          topic: input.topic || "Inbox",
          key_point: input.key_point,
          priority: input.priority || "B",
          last_read: input.last_read,
          file_link: input.file_link,
          notes: input.notes,
          is_archived: Boolean(input.is_archived),
          created_at: ts,
          updated_at: ts,
        });
      }
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["library_resources"], "readwrite", async (tx) => {
      const store = tx.objectStore("library_resources");
      if (input.id) {
        const cur = (await reqPromise(store.get(input.id))) as JournalLibraryResource | undefined;
        if (!cur) throw new Error("Resource not found.");
        await reqPromise(store.put({
          ...cur,
          ...input,
          file_name: cleanName,
          updated_at: ts,
          id: input.id,
        }));
      } else {
        await reqPromise(store.add({
          file_name: cleanName,
          topic: input.topic || "Inbox",
          key_point: input.key_point,
          priority: input.priority || "B",
          last_read: input.last_read,
          file_link: input.file_link,
          notes: input.notes,
          is_archived: Boolean(input.is_archived),
          created_at: ts,
          updated_at: ts,
        }));
      }
    });
  },

  async deleteResource(id: number): Promise<void> {
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      ls.resources = ls.resources.filter((r) => r.id !== id);
      writeLsState(ls);
      return;
    }
    const db = await openDb();
    await txRun(db, ["library_resources"], "readwrite", (tx) => tx.objectStore("library_resources").delete(id));
  },

  async saveChartImage(blob: Blob, fileName: string): Promise<string> {
    await ensureSeeded();
    const id = `img_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
    if (!hasIndexedDB()) {
      const ls = readLsState();
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(new Error("Failed to encode image."));
        reader.readAsDataURL(blob);
      });
      ls.images[id] = { dataUrl, mime_type: blob.type || "image/jpeg", file_name: fileName };
      writeLsState(ls);
      return `idb://${id}`;
    }
    const db = await openDb();
    const record: ChartImageRecord = {
      id,
      blob,
      mime_type: blob.type || "image/jpeg",
      file_name: fileName,
      created_at: nowIso(),
    };
    await txRun(db, ["chart_images"], "readwrite", (tx) => tx.objectStore("chart_images").put(record));
    return `idb://${id}`;
  },

  async loadChartImageUrl(ref: string): Promise<string | null> {
    if (!ref.startsWith("idb://")) return null;
    const id = ref.slice(6);
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      return ls.images[id]?.dataUrl ?? null;
    }
    const db = await openDb();
    const rec = await txRun(db, ["chart_images"], "readonly", (tx) =>
      tx.objectStore("chart_images").get(id),
    ) as ChartImageRecord | undefined;
    if (!rec?.blob) return null;
    return URL.createObjectURL(rec.blob);
  },

  async exportJsonBackup(): Promise<string> {
    const snap = await journalDb.loadAll();
    let images: Array<{ id: string; mime_type: string; file_name: string; data_url: string }> = [];
    if (hasIndexedDB()) {
      const db = await openDb();
      const recs = (await txRun(db, ["chart_images"], "readonly", (tx) =>
        tx.objectStore("chart_images").getAll(),
      )) as ChartImageRecord[];
      images = await Promise.all(
        recs.map(
          (r) =>
            new Promise<{ id: string; mime_type: string; file_name: string; data_url: string }>((resolve) => {
              const reader = new FileReader();
              reader.onload = () =>
                resolve({
                  id: r.id,
                  mime_type: r.mime_type,
                  file_name: r.file_name,
                  data_url: String(reader.result),
                });
              reader.readAsDataURL(r.blob);
            }),
        ),
      );
    } else {
      const ls = readLsState();
      images = Object.entries(ls.images).map(([id, v]) => ({
        id,
        mime_type: v.mime_type,
        file_name: v.file_name,
        data_url: v.dataUrl,
      }));
    }
    return JSON.stringify({ version: 1, exported_at: nowIso(), ...snap, images }, null, 2);
  },

  async importJsonBackup(jsonText: string): Promise<{ trades: number; mistakes: number; resources: number }> {
    const parsed = JSON.parse(jsonText);
    if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.trades)) {
      throw new Error("Invalid Journal JSON backup file.");
    }
    await ensureSeeded();
    if (!hasIndexedDB()) {
      const ls = readLsState();
      ls.settings = parsed.settings ?? ls.settings;
      if (parsed.lists) ls.listRows = Object.values(parsed.lists).flat() as JournalListOption[];
      ls.trades = parsed.trades ?? [];
      ls.mistakes = parsed.mistakes ?? [];
      ls.topics = parsed.topics ?? ls.topics;
      ls.resources = parsed.resources ?? [];
      ls.images = {};
      for (const im of parsed.images ?? []) {
        if (im?.id && im?.data_url) {
          ls.images[im.id] = { dataUrl: im.data_url, mime_type: im.mime_type || "image/jpeg", file_name: im.file_name || "chart.jpg" };
        }
      }
      writeLsState(ls);
      return { trades: ls.trades.length, mistakes: ls.mistakes.length, resources: ls.resources.length };
    }

    const imageBlobs: ChartImageRecord[] = [];
    for (const im of parsed.images ?? []) {
      if (im?.id && typeof im.data_url === "string" && im.data_url.startsWith("data:")) {
        const res = await fetch(im.data_url);
        const blob = await res.blob();
        imageBlobs.push({
          id: im.id,
          blob,
          mime_type: im.mime_type || blob.type || "image/jpeg",
          file_name: im.file_name || "chart.jpg",
          created_at: nowIso(),
        });
      }
    }

    const db = await openDb();
    await txRun(
      db,
      ["settings", "lists", "trades", "mistakes", "library_topics", "library_resources", "chart_images"],
      "readwrite",
      async (tx) => {
        for (const st of ["lists", "trades", "mistakes", "library_topics", "library_resources", "chart_images"]) {
          await reqPromise(tx.objectStore(st).clear());
        }
        if (parsed.settings) {
          await reqPromise(tx.objectStore("settings").put({ key: "default", ...parsed.settings }));
        }
        if (parsed.lists) {
          const flatLists = Object.values(parsed.lists).flat() as JournalListOption[];
          for (const opt of flatLists) {
            await reqPromise(tx.objectStore("lists").put(opt));
          }
        }
        for (const t of parsed.trades ?? []) await reqPromise(tx.objectStore("trades").put(t));
        for (const m of parsed.mistakes ?? []) await reqPromise(tx.objectStore("mistakes").put(m));
        for (const tp of parsed.topics ?? []) await reqPromise(tx.objectStore("library_topics").put(tp));
        for (const r of parsed.resources ?? []) await reqPromise(tx.objectStore("library_resources").put(r));
        for (const ib of imageBlobs) await reqPromise(tx.objectStore("chart_images").put(ib));
      },
    );
    return {
      trades: (parsed.trades ?? []).length,
      mistakes: (parsed.mistakes ?? []).length,
      resources: (parsed.resources ?? []).length,
    };
  },
};
