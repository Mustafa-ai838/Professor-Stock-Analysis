import { useEffect, useRef, useState } from "react";
import { Activity, Bell, CheckCircle2, Database, Download, Save, TrendingUp, Upload, UserRound } from "lucide-react";
import { ErrorState, LoadingState, PageHeading, Panel } from "../components/ui";
import { DEFAULT_OPEN_CHART_WITH, SETTINGS_VERSION, type OpenChartWithOption } from "../config/chartConfig";
import { notifySaveError, notifySaved, notifySaving, writeCachedJson } from "../services/persistence";
import { api } from "../services/api";

const PREFS_STORAGE_PREFIX = "psa_user_preferences_v1:";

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
  const [loading, setLoading] = useState(true);
  const [savingPrefs, setSavingPrefs] = useState(false);
  const [savingRsi, setSavingRsi] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [rsiMessage, setRsiMessage] = useState("");
  const [backupMessage, setBackupMessage] = useState("");
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const email = localStorage.getItem("psa_email") ?? "Demo account";

  useEffect(() => {
    let active = true;
    Promise.all([
      api.preferences(),
      api.screenerSettings().catch(() => ({ settings: {} as Record<string, unknown> })),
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
      const bundle = await api.exportUserData();
      const json = JSON.stringify(bundle, null, 2);
      const blob = new Blob([json], { type: "application/json;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      const day = new Date().toISOString().slice(0, 10);
      a.download = `professor-stocks-backup-${day}.json`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      setBackupMessage("Full JSON backup downloaded.");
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
    notifySaving("Importing...");
    try {
      const rawText = await file.text();
      const parsed = JSON.parse(rawText) as Record<string, unknown>;
      const res = await api.importUserData(parsed);
      notifySaved("Saved");
      setBackupMessage(res.message || "Backup imported successfully.");
      const [prefs, scr] = await Promise.all([api.preferences(), api.screenerSettings()]);
      setCurrency(prefs.currency || "PKR");
      setEmailAlerts(Boolean(prefs.email_alerts));
      setOpenChartWith(prefs.app_settings?.openChartWith === "last" ? "last" : "kse100");
      const s = (scr.settings || {}) as Record<string, unknown>;
      if (typeof s.dailyRsi === "string") setDailyRsi(s.dailyRsi);
      if (typeof s.weeklyRsi === "string") setWeeklyRsi(s.weeklyRsi);
      if (typeof s.monthlyRsi === "string") setMonthlyRsi(s.monthlyRsi);
    } catch (cause) {
      notifySaveError("Import failed");
      setError(cause instanceof Error ? cause.message : "Invalid backup JSON file.");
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
            <p className="helper-text">
              Your starred sectors, starred stocks, watchlist groups, alerts, screener strategies, and chart settings sync per account (v{SETTINGS_VERSION}).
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
