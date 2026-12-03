import { useEffect, useRef, useState } from "react";
import { Activity, Bell, CheckCircle2, Database, Download, Save, TrendingUp, Upload, UserRound } from "lucide-react";
import { ErrorState, LoadingState, PageHeading, Panel } from "../components/ui";
import { DEFAULT_OPEN_CHART_WITH, SETTINGS_VERSION, type OpenChartWithOption } from "../config/chartConfig";
import { notifySaveError, notifySaved, notifySaving, writeCachedJson } from "../services/persistence";
import {
  deleteLocalRecord,
  getBackupHistory,
  listLocalRecords,
  readLocalRecord,
  saveBackupHistory,
  writeLocalRecord,
  type BackupHistoryEntry,
} from "../services/localPersistence";
import { api } from "../services/api";

const PREFS_STORAGE_PREFIX = "psa_user_preferences_v1:";
const BACKUP_SCHEMA_VERSION = 1;

interface BackupPreview {
  bundle: Record<string, unknown>;
  fileName: string;
  accountMismatch: boolean;
  counts: {
    watchlist: number;
    groups: number;
    groupMembers: number;
    alerts: number;
    portfolio: number;
    notes: number;
    drawings: number;
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function mergeRowsByKey(
  existing: unknown,
  local: unknown,
  keyOf: (item: Record<string, unknown>) => string,
): Record<string, unknown>[] {
  const rows = new Map<string, Record<string, unknown>>();
  for (const value of [...(Array.isArray(existing) ? existing : []), ...(Array.isArray(local) ? local : [])]) {
    if (!isRecord(value)) continue;
    const key = keyOf(value);
    if (!key) continue;
    rows.set(key, { ...rows.get(key), ...value });
  }
  return Array.from(rows.values());
}

function mergeLocalIntoBackup(
  serverBundle: Record<string, unknown>,
  records: Array<{ key: string; value: unknown }>,
): Record<string, unknown> {
  const values = new Map(records.map((record) => [record.key, record.value]));
  const result = { ...serverBundle };
  const localWatchlist = values.get("api:/watchlist");
  if (isRecord(localWatchlist)) {
    result.watchlist = mergeRowsByKey(serverBundle.watchlist, localWatchlist.items, (item) => String(item.symbol ?? "").toUpperCase());
  }
  const localGroups = values.get("api:/watchlist/groups");
  if (isRecord(localGroups)) {
    const groupsByName = new Map<string, Record<string, unknown>>();
    for (const value of [
      ...(Array.isArray(serverBundle.watchlist_groups) ? serverBundle.watchlist_groups : []),
      ...(Array.isArray(localGroups.items) ? localGroups.items : []),
    ]) {
      if (!isRecord(value) || typeof value.name !== "string") continue;
      const key = value.name.toLowerCase();
      const previous = groupsByName.get(key);
      const symbols = new Set<string>();
      for (const symbol of [
        ...(Array.isArray(previous?.symbols) ? previous.symbols : []),
        ...(Array.isArray(value.symbols) ? value.symbols : []),
      ]) if (typeof symbol === "string") symbols.add(symbol.toUpperCase());
      groupsByName.set(key, { ...previous, ...value, symbols: Array.from(symbols) });
    }
    result.watchlist_groups = Array.from(groupsByName.values());
  }
  const localAlerts = values.get("api:/alerts");
  if (isRecord(localAlerts)) {
    result.price_alerts = mergeRowsByKey(
      serverBundle.price_alerts,
      localAlerts.items,
      (item) => `${String(item.symbol ?? "").toUpperCase()}:${String(item.condition ?? "")}:${String(item.target_price ?? "")}:${String(item.note ?? "")}`,
    );
  }
  const localPortfolio = values.get("api:/portfolio");
  if (isRecord(localPortfolio)) {
    result.portfolio = mergeRowsByKey(serverBundle.portfolio, localPortfolio.items, (item) => String(item.symbol ?? "").toUpperCase());
  }
  const localPrefs = values.get("api:/preferences");
  if (isRecord(localPrefs)) {
    result.preferences = {
      ...(isRecord(serverBundle.preferences) ? serverBundle.preferences : {}),
      currency: localPrefs.currency,
      email_alerts: localPrefs.email_alerts,
    };
    result.favorite_sectors = Array.from(new Set([
      ...(Array.isArray(serverBundle.favorite_sectors) ? serverBundle.favorite_sectors.filter((value): value is string => typeof value === "string") : []),
      ...(Array.isArray(localPrefs.favorite_sectors) ? localPrefs.favorite_sectors.filter((value): value is string => typeof value === "string") : []),
    ]));
    result.favorite_stocks = Array.from(new Set([
      ...(Array.isArray(serverBundle.favorite_stocks) ? serverBundle.favorite_stocks.filter((value): value is string => typeof value === "string") : []),
      ...(Array.isArray(localPrefs.favorite_stocks) ? localPrefs.favorite_stocks.filter((value): value is string => typeof value === "string") : []),
    ]));
    for (const [field, target] of [
      ["chart_settings", "chart_settings"],
      ["app_settings", "app_settings"],
      ["sector_returns_settings", "sector_returns_settings"],
    ]) {
      if (localPrefs[field] !== undefined) result[target] = localPrefs[field];
    }
  }
  const localFavorites = values.get("api:/favorites");
  if (isRecord(localFavorites)) {
    result.favorite_sectors = Array.from(new Set([
      ...(Array.isArray(result.favorite_sectors) ? result.favorite_sectors.filter((value): value is string => typeof value === "string") : []),
      ...(Array.isArray(localFavorites.favorite_sectors) ? localFavorites.favorite_sectors.filter((value): value is string => typeof value === "string") : []),
    ]));
    result.favorite_stocks = Array.from(new Set([
      ...(Array.isArray(result.favorite_stocks) ? result.favorite_stocks.filter((value): value is string => typeof value === "string") : []),
      ...(Array.isArray(localFavorites.favorite_stocks) ? localFavorites.favorite_stocks.filter((value): value is string => typeof value === "string") : []),
    ]));
  }
  const localScreener = values.get("api:/screener/settings");
  if (isRecord(localScreener) && isRecord(localScreener.settings)) {
    result.screener_settings = {
      ...(isRecord(serverBundle.screener_settings) ? serverBundle.screener_settings : {}),
      ...localScreener.settings,
    };
  }
  const localSectorReturns = values.get("api:/sector-returns/settings");
  if (isRecord(localSectorReturns) && isRecord(localSectorReturns.settings)) {
    result.sector_returns_settings = {
      ...(isRecord(result.sector_returns_settings) ? result.sector_returns_settings : {}),
      ...localSectorReturns.settings,
    };
  }
  const notes = new Map<string, Record<string, unknown>>();
  const drawings = new Map<string, Record<string, unknown>>();
  for (const record of records) {
    if (record.key.startsWith("api:/stock-notes/") && isRecord(record.value)) {
      notes.set(String(record.value.symbol ?? record.key.split("/").pop() ?? "").toUpperCase(), record.value);
    } else if (record.key.startsWith("api:/chart/drawings/") && isRecord(record.value)) {
      drawings.set(String(record.value.symbol ?? record.key.split("/").pop() ?? "").toUpperCase(), record.value);
    }
  }
  result.stock_notes = mergeRowsByKey(serverBundle.stock_notes, Array.from(notes.values()), (item) => String(item.symbol ?? "").toUpperCase());
  result.chart_drawings = mergeRowsByKey(serverBundle.chart_drawings, Array.from(drawings.values()), (item) => String(item.symbol ?? "").toUpperCase());
  return result;
}

function makeBackupPreview(value: unknown, fileName: string, currentEmail: string): BackupPreview {
  if (!isRecord(value)) throw new Error("The selected file is not a valid Professor Stock backup.");
  if (value.backup_schema_version !== undefined && value.backup_schema_version !== BACKUP_SCHEMA_VERSION) {
    throw new Error(`Unsupported backup format version: ${String(value.backup_schema_version)}.`);
  }
  const arrayFields = ["watchlist", "watchlist_groups", "price_alerts", "portfolio", "stock_notes", "chart_drawings"];
  if (!arrayFields.some((field) => field in value) && !("preferences" in value) && !("local_data" in value)) {
    throw new Error("The selected JSON does not contain Professor Stock backup data.");
  }
  for (const field of arrayFields) {
    if (value[field] !== undefined && !Array.isArray(value[field])) {
      throw new Error(`Backup field "${field}" must be an array.`);
    }
  }
  if (Array.isArray(value.watchlist)) {
    for (const entry of value.watchlist) {
      if (typeof entry !== "string" && (!isRecord(entry) || typeof entry.symbol !== "string" || !entry.symbol.trim())) {
        throw new Error("The backup contains an invalid Watchlist entry.");
      }
    }
  }
  if (Array.isArray(value.watchlist_groups)) {
    const names = new Set<string>();
    for (const group of value.watchlist_groups) {
      if (!isRecord(group) || typeof group.name !== "string" || !group.name.trim()) {
        throw new Error("The backup contains an invalid Watchlist group.");
      }
      const name = group.name.trim().toLowerCase();
      if (names.has(name)) throw new Error(`The backup contains duplicate Watchlist group "${group.name}".`);
      names.add(name);
      if (group.symbols !== undefined && (!Array.isArray(group.symbols) || !group.symbols.every((symbol) => typeof symbol === "string"))) {
        throw new Error(`Watchlist group "${group.name}" has invalid members.`);
      }
    }
  }
  if (Array.isArray(value.price_alerts)) {
    for (const alert of value.price_alerts) {
      if (!isRecord(alert) || typeof alert.symbol !== "string" || !alert.symbol.trim() ||
          (alert.condition !== "above" && alert.condition !== "below") ||
          typeof alert.target_price !== "number" || !Number.isFinite(alert.target_price) || alert.target_price <= 0) {
        throw new Error("The backup contains an invalid price alert.");
      }
    }
  }
  if (Array.isArray(value.portfolio)) {
    for (const holding of value.portfolio) {
      if (!isRecord(holding) || typeof holding.symbol !== "string" || !holding.symbol.trim() ||
          typeof holding.shares !== "number" || !Number.isFinite(holding.shares) || holding.shares <= 0 ||
          typeof holding.average_cost !== "number" || !Number.isFinite(holding.average_cost) || holding.average_cost <= 0) {
        throw new Error("The backup contains an invalid portfolio position.");
      }
    }
  }
  if (Array.isArray(value.stock_notes)) {
    for (const note of value.stock_notes) {
      if (!isRecord(note) || typeof note.symbol !== "string" || !note.symbol.trim() || typeof note.text !== "string") {
        throw new Error("The backup contains an invalid stock note.");
      }
    }
  }
  if (Array.isArray(value.chart_drawings)) {
    for (const drawing of value.chart_drawings) {
      if (!isRecord(drawing) || typeof drawing.symbol !== "string" || !drawing.symbol.trim() ||
          !Array.isArray(drawing.drawings) || drawing.drawings.length > 500 ||
          (drawing.hidden !== undefined && typeof drawing.hidden !== "boolean")) {
        throw new Error("The backup contains an invalid chart drawing document.");
      }
    }
  }
  if (value.local_data !== undefined && !Array.isArray(value.local_data)) {
    throw new Error('Backup field "local_data" must be an array.');
  }
  if (Array.isArray(value.local_data)) {
    for (const record of value.local_data) {
      if (!isRecord(record) || typeof record.key !== "string" || !record.key.startsWith("api:") || !("value" in record)) {
        throw new Error("The backup contains an invalid local snapshot record.");
      }
    }
  }
  const groups = Array.isArray(value.watchlist_groups) ? value.watchlist_groups.filter(isRecord) : [];
  const account = typeof value.account === "string" ? value.account.trim().toLowerCase() : "";
  return {
    bundle: value,
    fileName,
    accountMismatch: Boolean(account && currentEmail && account !== currentEmail.trim().toLowerCase()),
    counts: {
      watchlist: Array.isArray(value.watchlist) ? value.watchlist.length : 0,
      groups: groups.length,
      groupMembers: groups.reduce((count, group) => count + (Array.isArray(group.symbols) ? group.symbols.length : 0), 0),
      alerts: Array.isArray(value.price_alerts) ? value.price_alerts.length : 0,
      portfolio: Array.isArray(value.portfolio) ? value.portfolio.length : 0,
      notes: Array.isArray(value.stock_notes) ? value.stock_notes.length : 0,
      drawings: Array.isArray(value.chart_drawings) ? value.chart_drawings.length : 0,
    },
  };
}

function prefsStorageKey(): string {
  const email = localStorage.getItem("psa_email")?.trim().toLowerCase() || "guest";
  return `${PREFS_STORAGE_PREFIX}${email}`;
}

export function Settings() {
  const cachedPrefs = (() => {
    try {
      const raw = localStorage.getItem(prefsStorageKey());
      return raw ? (JSON.parse(raw) as { currency?: string; email_alerts?: boolean; updatedAt?: number }) : null;
    } catch {
      return null;
    }
  })();
  const cachedRsi = (() => {
    try {
      const raw = localStorage.getItem("psa_screener_rsi_settings");
      return raw ? (JSON.parse(raw) as { dailyRsi?: string; weeklyRsi?: string; monthlyRsi?: string; updatedAt?: number }) : null;
    } catch {
      return null;
    }
  })();

  const [currency, setCurrency] = useState(cachedPrefs?.currency || "PKR");
  const [emailAlerts, setEmailAlerts] = useState(Boolean(cachedPrefs?.email_alerts));
  const [openChartWith, setOpenChartWith] = useState<OpenChartWithOption>(DEFAULT_OPEN_CHART_WITH);
  const [dailyRsi, setDailyRsi] = useState(cachedRsi?.dailyRsi || "60");
  const [weeklyRsi, setWeeklyRsi] = useState(cachedRsi?.weeklyRsi || "60");
  const [monthlyRsi, setMonthlyRsi] = useState(cachedRsi?.monthlyRsi || "60");
  const [storageBackend, setStorageBackend] = useState<string>("unknown");
  const [storagePersistent, setStoragePersistent] = useState<boolean>(true);
  const [localSnapshotUsed, setLocalSnapshotUsed] = useState(false);
  const [loading, setLoading] = useState(true);
  const [savingPrefs, setSavingPrefs] = useState(false);
  const [savingRsi, setSavingRsi] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [rsiMessage, setRsiMessage] = useState("");
  const [backupMessage, setBackupMessage] = useState("");
  const [backupHistory, setBackupHistory] = useState<BackupHistoryEntry[]>([]);
  const [pendingBackup, setPendingBackup] = useState<BackupPreview | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const email = localStorage.getItem("psa_email") ?? "Demo account";

  useEffect(() => {
    let active = true;
    getBackupHistory()
      .then((history) => {
        if (active) setBackupHistory(history);
      })
      .catch((cause: Error) => {
        if (active) setBackupMessage(`Could not load local backup history: ${cause.message}`);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    Promise.all([
      api.preferences(),
      api.screenerSettings().catch(() => ({ settings: {} as Record<string, unknown>, local_only: false })),
    ])
      .then(([prefs, scr]) => {
        if (!active) return;
        // DB is the single source of truth; refresh localStorage cache from DB rather than overwriting DB with stale localStorage
        setCurrency(prefs.currency || "PKR");
        setEmailAlerts(Boolean(prefs.email_alerts));
        const mode: OpenChartWithOption = prefs.app_settings?.openChartWith === "last" ? "last" : "kse100";
        setOpenChartWith(mode);
        if (prefs.storage_backend) setStorageBackend(prefs.storage_backend);
        if (typeof prefs.storage_persistent === "boolean") setStoragePersistent(prefs.storage_persistent);
        setLocalSnapshotUsed(Boolean(prefs.local_only || scr.local_only));
        writeCachedJson(prefsStorageKey(), {
          settingsVersion: SETTINGS_VERSION,
          currency: prefs.currency || "PKR",
          email_alerts: Boolean(prefs.email_alerts),
          openChartWith: mode,
          updatedAt: Date.now(),
        });

        const s = (scr.settings || {}) as Record<string, unknown>;
        const nextD = typeof s.dailyRsi === "string" ? s.dailyRsi : (s.rsiDaily as { min?: string } | undefined)?.min;
        const nextW = typeof s.weeklyRsi === "string" ? s.weeklyRsi : (s.rsiWeekly as { min?: string } | undefined)?.min;
        const nextM = typeof s.monthlyRsi === "string" ? s.monthlyRsi : (s.rsiMonthly as { min?: string } | undefined)?.min;
        if (nextD) setDailyRsi(nextD);
        if (nextW) setWeeklyRsi(nextW);
        if (nextM) setMonthlyRsi(nextM);
        writeCachedJson("psa_screener_rsi_settings", {
          dailyRsi: nextD || "60",
          weeklyRsi: nextW || "60",
          monthlyRsi: nextM || "60",
          updatedAt: Date.now(),
        });
      })
      .catch((cause: Error) => {
        if (active) setError(cause.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  async function savePreferences() {
    setSavingPrefs(true);
    setError("");
    setMessage("");
    notifySaving("Saving...");
    try {
      const res = await api.savePreferences({
        currency,
        email_alerts: emailAlerts,
        app_settings: { settingsVersion: SETTINGS_VERSION, openChartWith },
      });
      writeCachedJson(prefsStorageKey(), {
        settingsVersion: SETTINGS_VERSION,
        currency,
        email_alerts: emailAlerts,
        openChartWith,
        updatedAt: Date.now(),
      });
      notifySaved("Saved");
      setMessage(res.message || "Preferences saved permanently.");
    } catch (cause) {
      notifySaveError("Save failed");
      setError(cause instanceof Error ? cause.message : "Could not save preferences.");
    } finally {
      setSavingPrefs(false);
    }
  }

  async function handleOpenChartWithChange(nextMode: OpenChartWithOption) {
    setOpenChartWith(nextMode);
    notifySaving("Saving...");
    try {
      await api.savePreferences({
        app_settings: { settingsVersion: SETTINGS_VERSION, openChartWith: nextMode },
      });
      notifySaved("Saved");
      setMessage(`Default chart mode saved: ${nextMode === "kse100" ? "KSE-100 Index" : "Last viewed stock"}.`);
    } catch (cause) {
      notifySaveError("Save failed");
      setError(cause instanceof Error ? cause.message : "Could not update default chart mode.");
    }
  }

  async function saveRsiStrategy() {
    setSavingRsi(true);
    setError("");
    setRsiMessage("");
    notifySaving("Saving...");
    try {
      const payload = {
        dailyRsi,
        weeklyRsi,
        monthlyRsi,
        settingsVersion: SETTINGS_VERSION,
        updatedAt: Date.now(),
      };
      localStorage.setItem("psa_screener_rsi_settings", JSON.stringify(payload));
      const res = await api.saveScreenerSettings(payload);
      notifySaved("Saved");
      setRsiMessage(res.message || "RSI Strategy settings saved permanently.");
    } catch (cause) {
      notifySaveError("Save failed");
      setError(cause instanceof Error ? cause.message : "Could not save RSI strategy.");
    } finally {
      setSavingRsi(false);
    }
  }

  async function handleExportMyData() {
    setExporting(true);
    setError("");
    setBackupMessage("");
    try {
      const [serverBundle, localRecords] = await Promise.all([api.exportUserData(), listLocalRecords()]);
      const bundle = {
        ...mergeLocalIntoBackup(serverBundle, localRecords),
        backup_schema_version: BACKUP_SCHEMA_VERSION,
        local_data: localRecords.filter((record) => record.key.startsWith("api:")).map(({ key, value }) => ({ key, value })),
      };
      const json = JSON.stringify(bundle, null, 2);
      const blob = new Blob([json], { type: "application/json;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      const day = new Date().toISOString().slice(0, 10);
      const fileName = `professor-stocks-backup-${day}.json`;
      a.download = fileName;
      const historyEntry: BackupHistoryEntry = {
        fileName,
        createdAt: new Date().toISOString(),
        recordCount: localRecords.filter((record) => record.key.startsWith("api:")).length,
      };
      let historyWarning = "";
      try {
        await saveBackupHistory(historyEntry);
        setBackupHistory((previous) => [historyEntry, ...previous].slice(0, 10));
      } catch (historyError) {
        console.error("The backup file was created, but browser backup history could not be updated.", historyError);
        historyWarning = " Backup history could not be updated.";
      }
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      setBackupMessage(`Versioned backup downloaded. It includes server data and this browser’s saved snapshots.${historyWarning}`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not export user data.");
    } finally {
      setExporting(false);
    }
  }

  async function handleImportFile(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setImporting(true);
    setError("");
    setBackupMessage("");
    try {
      const parsed: unknown = JSON.parse(await file.text());
      setPendingBackup(makeBackupPreview(parsed, file.name, localStorage.getItem("psa_email") ?? ""));
      setBackupMessage("");
    } catch (cause) {
      setPendingBackup(null);
      setError(cause instanceof Error ? cause.message : "Invalid backup JSON file.");
    } finally {
      setImporting(false);
    }
  }

  async function restorePendingBackup() {
    if (!pendingBackup) return;
    const { bundle, counts, accountMismatch, fileName } = pendingBackup;
    const summary = [
      `Restore ${fileName}?`,
      `${counts.watchlist} watchlist stocks; ${counts.groups} groups with ${counts.groupMembers} members;`,
      `${counts.alerts} alerts; ${counts.portfolio} portfolio positions;`,
      `${counts.notes} notes; ${counts.drawings} drawing documents.`,
      "Restore merges records and does not delete existing data.",
    ];
    if (accountMismatch) summary.push("Warning: this backup belongs to a different account.");
    if (!window.confirm(summary.join("\n"))) return;

    setImporting(true);
    setError("");
    setBackupMessage("");
    notifySaving("Importing...");
    try {
      const { backup_schema_version: _version, local_data: localData, exported_at: _exportedAt, account: _account, ...serverPayload } = bundle;
      const res = await api.importUserData(serverPayload);
      notifySaved("Saved");
      setBackupMessage(`${res.message} Collections are merged without deletion; settings included in the backup were applied.`);
      setPendingBackup(null);
      try {
        const replacedLocalKeys = new Set<string>();
        if (serverPayload.preferences || serverPayload.chart_settings || serverPayload.app_settings || serverPayload.sector_returns_settings) {
          await deleteLocalRecord("api:/preferences");
          replacedLocalKeys.add("api:/preferences");
        }
        if (serverPayload.screener_settings) {
          await deleteLocalRecord("api:/screener/settings");
          replacedLocalKeys.add("api:/screener/settings");
        }
        if (serverPayload.sector_returns_settings) {
          await deleteLocalRecord("api:/sector-returns/settings");
          replacedLocalKeys.add("api:/sector-returns/settings");
        }
        if (Array.isArray(localData)) {
          for (const record of localData) {
            if (!isRecord(record) || typeof record.key !== "string" || !record.key.startsWith("api:")) continue;
            if (replacedLocalKeys.has(record.key)) continue;
            const current = await readLocalRecord<unknown>(record.key);
            if (current === undefined) await writeLocalRecord(record.key, record.value);
          }
        }
        const [prefs, scr] = await Promise.all([api.preferences(), api.screenerSettings()]);
        setCurrency(prefs.currency || "PKR");
        setEmailAlerts(Boolean(prefs.email_alerts));
        setOpenChartWith(prefs.app_settings?.openChartWith === "last" ? "last" : "kse100");
        const s = (scr.settings || {}) as Record<string, unknown>;
        if (typeof s.dailyRsi === "string") setDailyRsi(s.dailyRsi);
        if (typeof s.weeklyRsi === "string") setWeeklyRsi(s.weeklyRsi);
        if (typeof s.monthlyRsi === "string") setMonthlyRsi(s.monthlyRsi);
      } catch (refreshError) {
        setError(`The server confirmed the backup restore, but local snapshots or settings could not be refreshed: ${refreshError instanceof Error ? refreshError.message : "unknown error"}.`);
      }
    } catch (cause) {
      notifySaveError("Import failed");
      setError(cause instanceof Error ? cause.message : "Could not restore this backup.");
    } finally {
      setImporting(false);
    }
  }

  return (
    <>
      <PageHeading title="Settings" description="Manage your account, RSI trading strategy, and display preferences." />
      {message && <div className="success-message">{message}</div>}
      {rsiMessage && <div className="success-message">{rsiMessage}</div>}
      {error && <ErrorState message={error} />}

      {loading ? (
        <LoadingState label="Loading account preferences…" />
      ) : (
        <div className="settings-grid">
          {/* RSI Trading Strategy Card */}
          <Panel title="RSI Strategy Settings">
            <div className="flex items-center gap-2 mb-3 text-emerald-400 text-xs font-semibold uppercase tracking-wider">
              <Activity size={16} />
              <span>Multi-Timeframe Strategy Thresholds</span>
            </div>
            <p className="helper-text mb-4">
              Configure your default RSI strategy for the Stock Screener. When stocks meet or exceed these thresholds across Daily, Weekly, and Monthly timeframes simultaneously, they match your strategy.
            </p>

            <div className="setting-row">
              <span>
                <b>Daily RSI Minimum</b>
                <small>Trigger threshold for short-term daily momentum.</small>
              </span>
              <select
                className="filter-select text-sm py-1.5 px-3 rounded-lg bg-slate-900 border border-slate-700 text-slate-100 font-semibold"
                value={dailyRsi}
                onChange={(e) => setDailyRsi(e.target.value)}
              >
                <option value="40">Above 40</option>
                <option value="45">Above 45</option>
                <option value="50">Above 50</option>
                <option value="55">Above 55</option>
                <option value="60">Above 60 (Professor Recommended)</option>
                <option value="65">Above 65</option>
                <option value="70">Above 70 (Overbought / Strong)</option>
                <option value="75">Above 75</option>
                <option value="80">Above 80</option>
                <option value="Any">Any (Disabled)</option>
              </select>
            </div>

            <div className="setting-row">
              <span>
                <b>Weekly RSI Minimum</b>
                <small>Trigger threshold for intermediate-term weekly momentum.</small>
              </span>
              <select
                className="filter-select text-sm py-1.5 px-3 rounded-lg bg-slate-900 border border-slate-700 text-slate-100 font-semibold"
                value={weeklyRsi}
                onChange={(e) => setWeeklyRsi(e.target.value)}
              >
                <option value="40">Above 40</option>
                <option value="45">Above 45</option>
                <option value="50">Above 50</option>
                <option value="55">Above 55</option>
                <option value="60">Above 60 (Professor Recommended)</option>
                <option value="65">Above 65</option>
                <option value="70">Above 70</option>
                <option value="75">Above 75</option>
                <option value="80">Above 80</option>
                <option value="Any">Any (Disabled)</option>
              </select>
            </div>

            <div className="setting-row">
              <span>
                <b>Monthly RSI Minimum</b>
                <small>Trigger threshold for long-term macro trend strength.</small>
              </span>
              <select
                className="filter-select text-sm py-1.5 px-3 rounded-lg bg-slate-900 border border-slate-700 text-slate-100 font-semibold"
                value={monthlyRsi}
                onChange={(e) => setMonthlyRsi(e.target.value)}
              >
                <option value="40">Above 40</option>
                <option value="45">Above 45</option>
                <option value="50">Above 50</option>
                <option value="55">Above 55</option>
                <option value="60">Above 60 (Professor Recommended)</option>
                <option value="65">Above 65</option>
                <option value="70">Above 70</option>
                <option value="75">Above 75</option>
                <option value="80">Above 80</option>
                <option value="Any">Any (Disabled)</option>
              </select>
            </div>

            <div className="pt-2 flex items-center justify-between">
              <button
                className="button"
                onClick={saveRsiStrategy}
                disabled={savingRsi}
              >
                <Save size={15} />
                {savingRsi ? "Saving Strategy…" : "Save RSI Strategy"}
              </button>
              <div className="text-xs text-slate-400 flex items-center gap-1.5">
                <CheckCircle2 size={13} className="text-emerald-400" />
                <span>Auto-loads on Screener page</span>
              </div>
            </div>
          </Panel>

          {/* Account & Database Sync Card */}
          <Panel title="Account & Persistence">
            <div className="account-card">
              <div className="account-avatar">
                <UserRound size={22} />
              </div>
              <div>
                <b>{email}</b>
                <span>
                  Storage: {storageBackend === "postgresql" ? "Shared PostgreSQL Database" : storageBackend === "sqlite_ephemeral_tmp" ? "Temporary Vercel /tmp (set DATABASE_URL!)" : "Local SQLite Database"}
                </span>
              </div>
            </div>
            {!storagePersistent && (
              <div className="error-state" style={{ marginTop: 10 }}>
                <span>
                  Warning: Ephemeral storage is active on this server. Set a shared PostgreSQL/Supabase DATABASE_URL so saved stars, watchlists, and strategies survive deployments.
                </span>
              </div>
            )}
            {localSnapshotUsed && (
              <div className="notice-banner stale" style={{ marginTop: 10 }}>
                <span className="notice-dot" />
                <span>Some values are restored from this browser’s local snapshot. Verify that they have synchronized before relying on another device.</span>
              </div>
            )}
            <p className="helper-text">
              Your starred sectors, starred stocks, watchlist groups, alerts, screener strategies, and chart settings are saved with the current account (v{SETTINGS_VERSION}); persistence depends on the configured server storage.
            </p>
            <p className="helper-text">
              IndexedDB snapshots and backup history are stored per browser/device. They do not synchronize across devices and do not make temporary Vercel storage permanent; download backups regularly.
            </p>
            <div className="settings-backup-actions">
              <button type="button" className="button" onClick={handleExportMyData} disabled={exporting}>
                <Download size={15} />
                {exporting ? "Exporting…" : "Export my data"}
              </button>
              <button
                type="button"
                className="screener-btn-reset"
                onClick={() => fileInputRef.current?.click()}
                disabled={importing}
              >
                <Upload size={15} />
                {importing ? "Importing…" : "Import"}
              </button>
              <input
                ref={fileInputRef}
                type="file"
                accept="application/json,.json"
                style={{ display: "none" }}
                onChange={handleImportFile}
              />
            </div>
            {backupMessage && <div className="success-message" style={{ marginTop: 10 }}>{backupMessage}</div>}
            {pendingBackup && (
              <div className="backup-preview" style={{ marginTop: 12 }}>
                <b>Backup preview · {pendingBackup.fileName}</b>
                <p className="helper-text">
                  {pendingBackup.counts.watchlist} watchlist stocks · {pendingBackup.counts.groups} groups ({pendingBackup.counts.groupMembers} members) · {pendingBackup.counts.alerts} alerts · {pendingBackup.counts.portfolio} positions · {pendingBackup.counts.notes} notes · {pendingBackup.counts.drawings} drawing documents
                </p>
                <p className="helper-text">Restore merges collections without deleting existing records; settings included in this backup are applied.</p>
                {pendingBackup.accountMismatch && (
                  <div className="error-state" style={{ marginBottom: 10 }}>
                    This backup account differs from the currently signed-in account. Confirm carefully before restoring.
                  </div>
                )}
                <div className="flex items-center gap-2">
                  <button type="button" className="button" onClick={() => void restorePendingBackup()} disabled={importing}>
                    {importing ? "Restoring…" : "Confirm restore"}
                  </button>
                  <button type="button" className="screener-btn-reset" onClick={() => setPendingBackup(null)} disabled={importing}>
                    Cancel
                  </button>
                </div>
              </div>
            )}
            {backupHistory.length > 0 && (
              <div className="helper-text" style={{ marginTop: 12 }}>
                <b>Recent browser backups</b>
                <ul>
                  {backupHistory.slice(0, 5).map((entry) => (
                    <li key={`${entry.fileName}-${entry.createdAt}`}>
                      {entry.fileName} · {new Date(entry.createdAt).toLocaleString()} · {entry.recordCount} local snapshots
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </Panel>

          {/* Chart Startup & Display preferences */}
          <Panel title="Chart & Display preferences">
            <div className="setting-row">
              <span>
                <b><TrendingUp size={15} /> Open chart with</b>
                <small>Choose what opens first when visiting the Chart page directly (default: KSE-100 Index).</small>
              </span>
              <div className="sr-kings-switch" role="group" aria-label="Open chart with">
                <button
                  type="button"
                  aria-pressed={openChartWith === "kse100"}
                  className={openChartWith === "kse100" ? "active" : ""}
                  onClick={() => void handleOpenChartWithChange("kse100")}
                >
                  KSE-100
                </button>
                <button
                  type="button"
                  aria-pressed={openChartWith === "last"}
                  className={openChartWith === "last" ? "active" : ""}
                  onClick={() => void handleOpenChartWithChange("last")}
                >
                  Last viewed stock
                </button>
              </div>
            </div>
            <div className="setting-row">
              <span>
                <b><Database size={15} /> Display currency</b>
                <small>PSX quotes and portfolio values are stored and displayed in Pakistani rupees.</small>
              </span>
              <strong className="preference-value">{currency}</strong>
            </div>
            <label className="setting-row">
              <span>
                <b><Bell size={15} /> Email alerts</b>
                <small>Preference is saved per user in the database.</small>
              </span>
              <input
                type="checkbox"
                checked={emailAlerts}
                onChange={(event) => setEmailAlerts(event.target.checked)}
              />
            </label>
            <button className="button" onClick={savePreferences} disabled={savingPrefs}>
              <Save size={15} />
              {savingPrefs ? "Saving…" : "Save preferences"}
            </button>
          </Panel>
        </div>
      )}
    </>
  );
}
