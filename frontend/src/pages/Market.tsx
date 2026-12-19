import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Bell, BellRing, Check, ChevronDown, Filter, Focus, FolderPlus, Info, Layers3, NotebookPen, Pencil, Plus, RotateCcw, Search, SlidersHorizontal, Star, Trash2, X } from "lucide-react";
import { ApiError, api } from "../services/api";
import { useAuth } from "../services/auth";
import {
  DEFAULT_CHART_NAME,
  DEFAULT_CHART_SYMBOL,
  DEFAULT_OPEN_CHART_WITH,
  DEFAULT_RSI_HEIGHT_RATIO,
  SETTINGS_VERSION,
  formatChartDisplaySymbol,
  isKse100Symbol,
  type OpenChartWithOption,
} from "../config/chartConfig";
import { formatSaveErrorReason, saveWithRetry, scopedCacheKey, writeCachedJson } from "../services/persistence";
import type { BatchQuoteItem, HistoryResponse, PricePoint, Stock, StockDetail, WatchlistGroup } from "../types";
import { GroupMembershipMenu } from "../components/GroupMembershipMenu";
import { formatDataUnavailableLabel, formatMarketClosedLabel, formatNumber, LoadingState } from "../components/ui";
import { matchesSectorFilter } from "../config/sectorMapping";
import { formatTimeHHMM, hasNoQuoteData, mergeStockQuotes, useMarketSchedule, usePolling } from "../hooks/usePolling";

const TradingViewChart = lazy(() =>
  import("../components/chart/TradingViewChart").then((m) => ({ default: m.TradingViewChart })),
);
import {
  IndicatorSettingsModal,
  IndicatorsMenu,
  type SettingsTarget,
} from "../components/chart/IndicatorModals";
import {
  DEFAULT_INDICATORS_STATE,
  type ChartIndicatorsState,
} from "../components/chart/indicatorsMath";
import {
  createPeriodBaseline,
  mergeQuoteIntoBars,
  type LiveQuoteLike,
  type PeriodVolumeBaseline,
} from "../components/chart/liveBarMerge";

const TIMEFRAMES = ["5m", "15m", "1H", "4H", "1D", "1W", "1M", "3M", "1Y"] as const;
const ALL_SECTOR_OPTIONS = [
  "Any Sector",
  "Materials",
  "Consumer Discretionary",
  "Textile",
  "Energy",
  "Financials",
  "Consumer Staples",
  "Health Care",
  "Industrials",
  "Utilities",
  "Real Estate",
  "Automobile Assembler",
  "Automobile Parts & Accessories",
  "Banks",
  "Cement",
  "Chemicals",
  "E&P",
  "Fertilizer",
  "Food & Personal Care Products",
  "Glass & Ceramics",
  "Insurance",
  "Inv. Banks / Inv. Cos. / Securities",
  "Leather & Tanneries",
  "Miscellaneous",
  "Oil & Gas",
  "Oil & Gas Marketing Companies",
  "Paper & Board",
  "Pharmaceuticals",
  "Power Generation & Distribution",
  "Property",
  "Refinery",
  "Sugar & Allied Industries",
  "Synthetic & Rayon",
  "Technology & Communication",
  "Textile Composite",
  "Textile Spinning",
  "Textile Weaving",
  "Tobacco",
  "Transport",
  "Vanaspati & Allied Industries",
  "Woollen",
] as const;

const MA_PRESETS = [
  { length: 20, color: "#2962ff" },
  { length: 50, color: "#ff9800" },
  { length: 200, color: "#e11d48" },
  { length: 100, color: "#089981" },
];

function matchesWatchlistSector(stockSector: string, filter: string): boolean {
  return matchesSectorFilter(stockSector, filter);
}

function getFirstActiveSettingsTarget(ind: ChartIndicatorsState): SettingsTarget | null {
  if (ind.mas.length > 0) return { kind: "ma", id: ind.mas[0].id };
  if (ind.bollinger.enabled) return { kind: "bollinger" };
  if (ind.volume.enabled) return { kind: "volume" };
  if (ind.rsi.enabled) return { kind: "rsi" };
  return null;
}

void getFirstActiveSettingsTarget;

const CHART_SETTINGS_STORAGE_KEY = "psa_chart_settings";
const CHART_SETTINGS_USER_PREFIX = "psa_chart_settings_v1:";

function chartSettingsStorageKey(): string {
  const email = localStorage.getItem("psa_email")?.trim().toLowerCase() || "guest";
  return `${CHART_SETTINGS_USER_PREFIX}${email}`;
}

const FAVORITE_SECTORS_STORAGE_PREFIX = "psa_favorite_sectors_v1:";

function favoriteSectorsStorageKey(): string {
  const email = localStorage.getItem("psa_email")?.trim().toLowerCase() || "guest";
  return `${FAVORITE_SECTORS_STORAGE_PREFIX}${email}`;
}

function normalizeFavoriteSectors(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  const valid = new Set<string>(ALL_SECTOR_OPTIONS.filter((s) => s !== "Any Sector"));
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item === "string" && valid.has(item) && !seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

function loadCachedFavoriteSectors(): string[] {
  try {
    const raw = localStorage.getItem(favoriteSectorsStorageKey());
    if (raw) return normalizeFavoriteSectors(JSON.parse(raw));
  } catch {
    // fallback
  }
  return [];
}

interface PersistedChartSettings {
  settingsVersion?: number;
  styleV3Applied?: boolean;
  indicators?: ChartIndicatorsState;
  timeframe?: string;
  logScale?: boolean;
  chartType?: "candles" | "line";
  paneHeights?: {
    rsiRatio?: number;
  };
  rsiHeightRatio?: number;
  favoriteSectors?: string[];
  lastSector?: string;
  openChartWith?: OpenChartWithOption;
  lastViewedSymbol?: string;
  rightPanel?: "watchlist" | "sectors" | "alerts" | "notifications" | "info" | "notes" | null;
  focusMode?: boolean;
  updatedAt?: number;
}

const APP_CHART_CACHE_PREFIX = "psa_app_chart_prefs_v2";

function loadCachedAppPrefs(): { openChartWith: OpenChartWithOption; lastViewedSymbol: string; lastSector: string } {
  try {
    const raw = localStorage.getItem(scopedCacheKey(APP_CHART_CACHE_PREFIX));
    if (raw) {
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      return {
        openChartWith: parsed.openChartWith === "last" ? "last" : DEFAULT_OPEN_CHART_WITH,
        lastViewedSymbol:
          typeof parsed.lastViewedSymbol === "string" && parsed.lastViewedSymbol.trim()
            ? parsed.lastViewedSymbol.trim().toUpperCase()
            : DEFAULT_CHART_SYMBOL,
        lastSector:
          typeof parsed.lastSector === "string" && parsed.lastSector.trim()
            ? parsed.lastSector
            : "Any Sector",
      };
    }
  } catch {
    // ignore
  }
  return {
    openChartWith: DEFAULT_OPEN_CHART_WITH,
    lastViewedSymbol: DEFAULT_CHART_SYMBOL,
    lastSector: "Any Sector",
  };
}

function normalizeLoadedIndicators(
  raw?: Partial<ChartIndicatorsState>,
  sourceVersion = 2,
  styleV3Applied = false,
): ChartIndicatorsState {
  if (!raw) return structuredClone(DEFAULT_INDICATORS_STATE);
  const ind: ChartIndicatorsState = {
    ...DEFAULT_INDICATORS_STATE,
    ...raw,
    rsi: { ...DEFAULT_INDICATORS_STATE.rsi, ...(raw.rsi || {}) },
    volume: { ...DEFAULT_INDICATORS_STATE.volume, ...(raw.volume || {}) },
    bollinger: { ...DEFAULT_INDICATORS_STATE.bollinger, ...(raw.bollinger || {}) },
    mas: Array.isArray(raw.mas) ? raw.mas : DEFAULT_INDICATORS_STATE.mas,
  };
  // Automatically migrate legacy 70/30 defaults to requested 60/40 defaults
  if (ind.rsi.upperLevel === 70 && ind.rsi.lowerLevel === 30) {
    ind.rsi.upperLevel = 60;
    ind.rsi.lowerLevel = 40;
    if (ind.rsi.upperColor === "#f23645") {
      ind.rsi.upperColor = "#089981";
    }
  }
  // Migrate legacy blue Bollinger (#2196f3) to new TradingView colors
  if (ind.bollinger.bandColor === "#2196f3" || ind.bollinger.upperColor === "#2196f3") {
    ind.bollinger.basisColor = "#089981";
    ind.bollinger.bandColor = "#089981";
    ind.bollinger.upperColor = "#089981";
    ind.bollinger.lowerColor = "#e91e63";
    ind.bollinger.fillColor = "#2196f3";
    ind.bollinger.fillOpacity = 0.04;
  }
  // One-time v3 refinement upgrade (thin 1px lines, lighter BB/Volume opacity while preserving 60/40 bands)
  if (!styleV3Applied && sourceVersion < 3) {
    ind.rsi.lineWidth = 1;
    if ((ind.rsi.fillOpacity ?? 0.06) > 0.08) ind.rsi.fillOpacity = 0.05;
    ind.bollinger.lineWidth = 1;
    ind.bollinger.basisLineWidth = 1;
    ind.bollinger.upperLineWidth = 1;
    ind.bollinger.lowerLineWidth = 1;
    if ((ind.bollinger.fillOpacity ?? 0.08) >= 0.08) ind.bollinger.fillOpacity = 0.06;
    if ((ind.volume.opacity ?? 0.6) >= 0.55) ind.volume.opacity = 0.5;
  }
  if (!ind.rsi.upperLineStyle) ind.rsi.upperLineStyle = "dashed";
  if (!ind.rsi.lowerLineStyle) ind.rsi.lowerLineStyle = "dashed";
  if (!ind.rsi.middleLineStyle) ind.rsi.middleLineStyle = "dotted";
  if (!ind.rsi.lineStyle) ind.rsi.lineStyle = "solid";
  if (ind.rsi.showUpper === undefined) ind.rsi.showUpper = true;
  if (ind.rsi.showLower === undefined) ind.rsi.showLower = true;
  if (!ind.rsi.upperColor) ind.rsi.upperColor = "#089981";
  if (!ind.rsi.lowerColor) ind.rsi.lowerColor = "#089981";
  if (!ind.bollinger.upperColor) ind.bollinger.upperColor = ind.bollinger.bandColor || "#2196f3";
  if (!ind.bollinger.lowerColor) ind.bollinger.lowerColor = ind.bollinger.bandColor || "#2196f3";
  if (!ind.bollinger.fillColor) ind.bollinger.fillColor = ind.bollinger.upperColor || "#2196f3";
  if (!ind.bollinger.basisLineStyle) ind.bollinger.basisLineStyle = "solid";
  if (!ind.bollinger.upperLineStyle) ind.bollinger.upperLineStyle = "solid";
  if (!ind.bollinger.lowerLineStyle) ind.bollinger.lowerLineStyle = "solid";
  if (ind.bollinger.showUpper === undefined) ind.bollinger.showUpper = true;
  if (ind.bollinger.showLower === undefined) ind.bollinger.showLower = true;
  return ind;
}

function resolveRsiRatio(parsed: PersistedChartSettings | null | undefined): number {
  const raw = parsed?.paneHeights?.rsiRatio ?? parsed?.rsiHeightRatio;
  if (typeof raw === "number" && Number.isFinite(raw)) {
    return Math.max(0.12, Math.min(0.75, raw));
  }
  return DEFAULT_RSI_HEIGHT_RATIO;
}

function loadCachedChartSettings(): {
  indicators: ChartIndicatorsState;
  timeframe: string;
  logScale: boolean;
  chartType: "candles" | "line";
  rsiHeightRatio: number;
  updatedAt: number;
} {
  try {
    const raw =
      localStorage.getItem(chartSettingsStorageKey()) ??
      localStorage.getItem(CHART_SETTINGS_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as PersistedChartSettings;
      if (parsed && typeof parsed === "object") {
        const ver = typeof parsed.settingsVersion === "number" ? parsed.settingsVersion : 1;
        return {
          indicators: normalizeLoadedIndicators(parsed.indicators, ver, Boolean(parsed.styleV3Applied)),
          timeframe: typeof parsed.timeframe === "string" ? parsed.timeframe : "1D",
           logScale: Boolean(parsed.logScale),
           chartType: parsed.chartType === "line" ? "line" : "candles",
           rsiHeightRatio: resolveRsiRatio(parsed),
          updatedAt: typeof parsed.updatedAt === "number" && Number.isFinite(parsed.updatedAt) ? parsed.updatedAt : 0,
        };
      }
    }
  } catch {
    // fallback
  }
  return {
    indicators: structuredClone(DEFAULT_INDICATORS_STATE),
    timeframe: "1D",
     logScale: true,
     chartType: "candles",
     rsiHeightRatio: DEFAULT_RSI_HEIGHT_RATIO,
    updatedAt: 0,
  };
}

export function Market() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialAppPrefs = useMemo(() => loadCachedAppPrefs(), []);
  const urlSymbol = searchParams.get("symbol")?.trim().toUpperCase() || "";
  const initialSymbol =
    urlSymbol ||
    (initialAppPrefs.openChartWith === "last" && initialAppPrefs.lastViewedSymbol
      ? initialAppPrefs.lastViewedSymbol
      : DEFAULT_CHART_SYMBOL);

  const initialSettings = useMemo(() => loadCachedChartSettings(), []);
  const [selectedSymbol, setSelectedSymbol] = useState(initialSymbol);
  const [openChartWith, setOpenChartWith] = useState<OpenChartWithOption>(initialAppPrefs.openChartWith);
  const [lastViewedSymbol, setLastViewedSymbol] = useState<string>(initialAppPrefs.lastViewedSymbol);
  const openChartWithRef = useRef<OpenChartWithOption>(openChartWith);
  openChartWithRef.current = openChartWith;
  const lastViewedSymbolRef = useRef<string>(lastViewedSymbol);
  lastViewedSymbolRef.current = lastViewedSymbol;

  const paramSymbol = searchParams.get("symbol")?.trim().toUpperCase() || "";
  useEffect(() => {
    if (paramSymbol && paramSymbol !== selectedSymbol) {
      setSelectedSymbol(paramSymbol);
    }
  }, [paramSymbol, selectedSymbol]);
  const initialResolvedTimeframe =
    isKse100Symbol(initialSymbol) && ["5M", "15M", "1H", "4H"].includes(initialSettings.timeframe.toUpperCase())
      ? "1D"
      : initialSettings.timeframe;
  const [timeframe, setTimeframe] = useState<string>(initialResolvedTimeframe);
  const [selectedDetail, setSelectedDetail] = useState<StockDetail | null>(null);
  const [kse100Quote, setKse100Quote] = useState<StockDetail | null>(() => api.getCachedStock(DEFAULT_CHART_SYMBOL));
  const [historyMeta, setHistoryMeta] = useState<Omit<HistoryResponse, "items"> | null>(null);
  const [bars, setBars] = useState<PricePoint[]>([]);
  const [loadingChart, setLoadingChart] = useState(true);
  const [chartError, setChartError] = useState("");

  // Synced SQLite Watchlist state (shared with Main Watchlist)
  const schedule = useMarketSchedule();
  const [watchlistStocks, setWatchlistStocks] = useState<(Stock & { unsaved?: boolean })[]>([]);
  const watchlistStocksRef = useRef<(Stock & { unsaved?: boolean })[]>([]);
  watchlistStocksRef.current = watchlistStocks;
  const [watchlistGroups, setWatchlistGroups] = useState<WatchlistGroup[]>([]);
  const [activeGroupId, setActiveGroupId] = useState<number | null>(null);
  const [screenerTabActive, setScreenerTabActive] = useState(false);
  const [newGroupName, setNewGroupName] = useState("");
  const [showGroupCreate, setShowGroupCreate] = useState(false);
  const [editingGroupId, setEditingGroupId] = useState<number | null>(null);
  const [editingGroupName, setEditingGroupName] = useState("");
  const [catalogStocks, setCatalogStocks] = useState<Stock[]>(() => api.getCachedStockCatalog() ?? []);
  const watchlistLoadSeqRef = useRef(0);
  const pendingAddSymbolsRef = useRef<Set<string>>(new Set());
  const { token } = useAuth();
  const authToken = token ?? "";

  const [loadingWatchlist, setLoadingWatchlist] = useState(true);
  const [selectedSector, setSelectedSector] = useState<string>(initialAppPrefs.lastSector || "Any Sector");
  const selectedSectorRef = useRef<string>(selectedSector);
  selectedSectorRef.current = selectedSector;
  const [favoriteSectors, setFavoriteSectors] = useState<string[]>(() => loadCachedFavoriteSectors());
  const [sectorMenuOpen, setSectorMenuOpen] = useState(false);
  const [showFavoritesOnly, setShowFavoritesOnly] = useState(false);
  const sectorPickerRef = useRef<HTMLDivElement | null>(null);
  const [addQuery, setAddQuery] = useState("");
  const [addSuggestions, setAddSuggestions] = useState<Stock[]>([]);
  const [addingBusy, setAddingBusy] = useState(false);
  const [wlNotice, setWlNotice] = useState<{ kind: "success" | "error"; text: string } | null>(null);
  const [deleteGroupConfirm, setDeleteGroupConfirm] = useState<{ id: number; name: string } | null>(null);
  const [lastListUpdated, setLastListUpdated] = useState<string | null>(null);
  const [lastCheckedAt, setLastCheckedAt] = useState<string | null>(null);
  const [listRefreshError, setListRefreshError] = useState<string | null>(null);
  const prevPricesRef = useRef<Map<string, number>>(new Map());
  const [priceChangeTimes, setPriceChangeTimes] = useState<Record<string, string>>({});

  // TradingView Indicators & Modals state (cached in localStorage & synced with SQLite)
  const [indicators, setIndicators] = useState<ChartIndicatorsState>(initialSettings.indicators);
  const [logScale, setLogScale] = useState<boolean>(initialSettings.logScale);
  const [chartType, setChartType] = useState<"candles" | "line">(initialSettings.chartType ?? "candles");
  const [rsiHeightRatio, setRsiHeightRatio] = useState<number>(initialSettings.rsiHeightRatio);
  const [showIndicatorsMenu, setShowIndicatorsMenu] = useState(false);
  const [settingsTarget, setSettingsTarget] = useState<SettingsTarget | null>(null);
  type RightPanel = "watchlist" | "sectors" | "alerts" | "notifications" | "info" | "notes";
  const [rightPanel, setRightPanel] = useState<RightPanel | null>("watchlist");
  const [focusMode, setFocusMode] = useState(false);
  const [alerts, setAlerts] = useState<import("../types").PriceAlertItem[]>([]);
  const [stockNote, setStockNote] = useState("");
  const [savingNote, setSavingNote] = useState(false);
  const [alertTarget, setAlertTarget] = useState("");
  const [alertCondition, setAlertCondition] = useState<"above" | "below">("above");
  const [sectorStockQuery, setSectorStockQuery] = useState("");
  const [sectorsPanelScreener, setSectorsPanelScreener] = useState(false);
  const [sectorStockRows, setSectorStockRows] = useState<Stock[]>([]);
  const [favoriteStockSymbols, setFavoriteStockSymbols] = useState<Set<string>>(new Set());
  const [notificationPrices, setNotificationPrices] = useState<Record<string, number>>({});
  const rightPanelRef = useRef<RightPanel | null>("watchlist");
  const focusModeRef = useRef(false);
  rightPanelRef.current = rightPanel;
  focusModeRef.current = focusMode;

  const indicatorsRef = useRef(indicators);
  indicatorsRef.current = indicators;
  const timeframeRef = useRef(timeframe);
  timeframeRef.current = timeframe;
  const logScaleRef = useRef(logScale);
  logScaleRef.current = logScale;
  const chartTypeRef = useRef(chartType);
  chartTypeRef.current = chartType;
  const rsiHeightRatioRef = useRef(rsiHeightRatio);
  rsiHeightRatioRef.current = rsiHeightRatio;
  const favoriteSectorsRef = useRef(favoriteSectors);
  favoriteSectorsRef.current = favoriteSectors;

  const persistChartVisualSettings = useCallback(
    (
      nextIndicators: ChartIndicatorsState,
      nextTf: string,
      opts?: { logScale?: boolean; rsiHeightRatio?: number },
    ) => {
      const nextLog = opts?.logScale ?? logScaleRef.current;
      const nextRatio = opts?.rsiHeightRatio ?? rsiHeightRatioRef.current;
      const payload: PersistedChartSettings = {
        settingsVersion: SETTINGS_VERSION,
        styleV3Applied: true,
        indicators: nextIndicators,
        timeframe: nextTf,
         logScale: nextLog,
         chartType: chartTypeRef.current,
         paneHeights: { rsiRatio: nextRatio },
        rightPanel: rightPanelRef.current,
        focusMode: focusModeRef.current,
        updatedAt: Date.now(),
      };
      const json = JSON.stringify(payload);
      void saveWithRetry(
        "chart visual settings",
        () => api.savePreferences({ chart_settings: json }),
        {
          onSaved: () => {
            try {
              localStorage.setItem(chartSettingsStorageKey(), json);
              localStorage.setItem(CHART_SETTINGS_STORAGE_KEY, json);
            } catch {
              // ignore storage errors
            }
          },
        },
      ).catch(() => {
        // saveWithRetry already logs real cause and updates save badge
      });
    },
    [],
  );

  const persistAppSettingPatch = useCallback(
    (patch: { openChartWith?: OpenChartWithOption; lastViewedSymbol?: string; lastSector?: string }, contextLabel: string) => {
      const appPatch = { settingsVersion: SETTINGS_VERSION, ...patch };
      void saveWithRetry(
        contextLabel,
        () => api.savePreferences({ app_settings: appPatch }),
        {
          onSaved: () => {
            try {
              writeCachedJson(scopedCacheKey(APP_CHART_CACHE_PREFIX), {
                settingsVersion: SETTINGS_VERSION,
                openChartWith: patch.openChartWith ?? openChartWithRef.current,
                lastViewedSymbol: patch.lastViewedSymbol ?? lastViewedSymbolRef.current,
                lastSector: patch.lastSector ?? selectedSectorRef.current,
              });
            } catch {
              // ignore storage errors
            }
          },
        },
      ).catch(() => {
        // saveWithRetry already logs real cause and updates save badge
      });
    },
    [],
  );

  // Authoritative database hydration (show fast cache immediately, then adopt DB as source of truth)
  useEffect(() => {
    let active = true;
    const cachedFavs = loadCachedFavoriteSectors();
    setFavoriteSectors(cachedFavs);
    api
      .preferences()
      .then((res) => {
        if (!active) return;
        const appCfg = res.app_settings;
        const resolvedOpenWith: OpenChartWithOption =
          appCfg?.openChartWith === "last" ? "last" : DEFAULT_OPEN_CHART_WITH;
        const resolvedLastSym =
          typeof appCfg?.lastViewedSymbol === "string" && appCfg.lastViewedSymbol.trim()
            ? appCfg.lastViewedSymbol.trim().toUpperCase()
            : DEFAULT_CHART_SYMBOL;
        const resolvedSector =
          typeof appCfg?.lastSector === "string" && appCfg.lastSector.trim()
            ? appCfg.lastSector
            : "Any Sector";

        setOpenChartWith(resolvedOpenWith);
        setLastViewedSymbol(resolvedLastSym);
        setSelectedSector(resolvedSector);
        writeCachedJson(scopedCacheKey(APP_CHART_CACHE_PREFIX), {
          settingsVersion: SETTINGS_VERSION,
          openChartWith: resolvedOpenWith,
          lastViewedSymbol: resolvedLastSym,
          lastSector: resolvedSector,
        });

        const explicitUrlSym = new URLSearchParams(window.location.search).get("symbol")?.trim().toUpperCase();
        if (!explicitUrlSym) {
          const targetSym = resolvedOpenWith === "last" && resolvedLastSym ? resolvedLastSym : DEFAULT_CHART_SYMBOL;
          setSelectedSymbol(targetSym);
        }

        if (Array.isArray(res.favorite_sectors)) {
          const dbFavs = normalizeFavoriteSectors(res.favorite_sectors);
          setFavoriteSectors(dbFavs);
          localStorage.setItem(favoriteSectorsStorageKey(), JSON.stringify(dbFavs));
        }
        if (Array.isArray(res.favorite_stocks)) {
          setFavoriteStockSymbols(new Set(res.favorite_stocks.map((s) => s.toUpperCase())));
        }

        if (res.chart_settings && res.chart_settings !== "{}") {
          try {
            const parsed = JSON.parse(res.chart_settings) as PersistedChartSettings;
            if (parsed && typeof parsed === "object") {
              const parsedVer = typeof parsed.settingsVersion === "number" ? parsed.settingsVersion : 1;
              if (parsed.indicators) {
                setIndicators((prev) =>
                  normalizeLoadedIndicators(
                    {
                      ...prev,
                      ...parsed.indicators,
                    },
                    parsedVer,
                    Boolean(parsed.styleV3Applied),
                  ),
                );
              }
              if (typeof parsed.logScale === "boolean") {
                setLogScale(parsed.logScale);
              }
              if (parsed.paneHeights?.rsiRatio !== undefined || parsed.rsiHeightRatio !== undefined) {
                setRsiHeightRatio(resolveRsiRatio(parsed));
              }
              if (typeof parsed.timeframe === "string") {
                const targetSym =
                  explicitUrlSym ||
                  (resolvedOpenWith === "last" && resolvedLastSym ? resolvedLastSym : DEFAULT_CHART_SYMBOL);
                if (isKse100Symbol(targetSym) && ["5M", "15M", "1H", "4H"].includes(parsed.timeframe.toUpperCase())) {
                  setTimeframe("1D");
                } else {
                  setTimeframe(parsed.timeframe);
                }
              }
              if (
                parsed.rightPanel === null ||
                ["watchlist", "sectors", "alerts", "notifications", "info", "notes"].includes(String(parsed.rightPanel))
              ) {
                setRightPanel(parsed.rightPanel ?? null);
              }
              if (typeof parsed.focusMode === "boolean") {
                setFocusMode(parsed.focusMode);
              }
              if (typeof parsed.lastSector === "string" && !appCfg?.lastSector) {
                setSelectedSector(parsed.lastSector);
              }
              localStorage.setItem(chartSettingsStorageKey(), res.chart_settings);
              localStorage.setItem(CHART_SETTINGS_STORAGE_KEY, res.chart_settings);
            }
          } catch {
            // ignore parse error
          }
        }
      })
      .catch(() => {
        // Offline / keep fast cache
      });

    api
      .watchlistGroups()
      .then((res) => {
        if (active) setWatchlistGroups(res.items ?? []);
      })
      .catch(() => {});

    api
      .stock(DEFAULT_CHART_SYMBOL)
      .then((q) => {
        if (active) setKse100Quote(q);
      })
      .catch(() => {});

    return () => {
      active = false;
    };
  }, [authToken]);

  const loadWatchlist = useCallback(async () => {
    const seq = ++watchlistLoadSeqRef.current;
    try {
      const data = await api.watchlist();
      if (watchlistLoadSeqRef.current !== seq) return;
      setWatchlistStocks((prev) => {
        const unsaved = prev.filter((item) => item.unsaved);
        const loaded = data.items ?? [];
        const loadedSet = new Set(loaded.map((s) => s.symbol.toUpperCase()));
        return [...loaded, ...unsaved.filter((u) => !loadedSet.has(u.symbol.toUpperCase()))];
      });
      if (data.last_updated) setLastListUpdated(data.last_updated);
      setListRefreshError(null);
    } catch (err) {
      if (watchlistLoadSeqRef.current !== seq) return;
      const errTime = formatTimeHHMM();
      setListRefreshError(
        err instanceof ApiError && err.status === 401
          ? `Session expired — please sign in again (${errTime})`
          : `Could not refresh (${errTime})`,
      );
    } finally {
      if (watchlistLoadSeqRef.current === seq) setLoadingWatchlist(false);
    }
  }, []);

  // Load saved watchlist from database once on mount or login change; refreshes never alter membership
  useEffect(() => {
    setLoadingWatchlist(true);
    void loadWatchlist();
  }, [loadWatchlist, authToken]);

  // Unified live refresh (1m while market open, stopped when closed): ONE batched request for header + all site symbols
  const pollLiveData = useCallback(async () => {
    const currentWl = watchlistStocksRef.current;
    if (!selectedSymbol && currentWl.length === 0) return;

    try {
      const [batch, kseRes] = await Promise.all([
        api.quotes(),
        api.stock(DEFAULT_CHART_SYMBOL).catch(() => null),
      ]);
      if (kseRes) {
        setKse100Quote(kseRes);
      }
      const bySymbol = new Map<string, BatchQuoteItem>(
        (batch.items ?? []).map((q) => [q.symbol.toUpperCase(), q]),
      );
      if (kseRes) {
        bySymbol.set(DEFAULT_CHART_SYMBOL, {
          symbol: DEFAULT_CHART_SYMBOL,
          price: kseRes.price,
          change: kseRes.change,
          change_pct: kseRes.change_pct,
          volume: kseRes.volume,
          open: kseRes.open,
          high: kseRes.high,
          low: kseRes.low,
          previous_close: kseRes.previous_close,
          updated_at: kseRes.updated_at,
          last_traded: kseRes.last_traded,
          freshness_status: kseRes.freshness_status,
          data_source: kseRes.data_source,
        });
      }
      const missingSet = new Set((batch.missing_symbols ?? []).map((s) => s.toUpperCase()));
      if (kseRes) missingSet.delete(DEFAULT_CHART_SYMBOL);

      setWatchlistStocks((prev) => mergeStockQuotes(prev, bySymbol, missingSet, true));
      setCatalogStocks((prev) => mergeStockQuotes(prev, bySymbol, missingSet, false));

      const symUpper = selectedSymbol.toUpperCase();
      const selectedQuote = bySymbol.get(symUpper);
      const selectedMissing =
        !isKse100Symbol(symUpper) &&
        (missingSet.has(symUpper) ||
          !selectedQuote ||
          selectedQuote.freshness_status === "UNAVAILABLE" ||
          !Number.isFinite(selectedQuote.price) ||
          selectedQuote.price <= 0);

      if (selectedMissing) {
        setSelectedDetail((prev) => {
          if (!prev || prev.symbol.toUpperCase() !== symUpper) return prev;
          return {
            ...prev,
            no_data: true,
            freshness_status: "UNAVAILABLE",
          };
        });
      } else if (selectedQuote) {
        freshestQuoteRef.current = selectedQuote;
        setSelectedDetail((prev) => {
          if (!prev || prev.symbol.toUpperCase() !== symUpper) return prev;
          return {
            ...prev,
            price: selectedQuote.price,
            change: selectedQuote.change !== undefined ? selectedQuote.change : prev.change,
            change_pct: selectedQuote.change_pct,
            volume: selectedQuote.volume !== undefined ? selectedQuote.volume : prev.volume,
            open: selectedQuote.open ?? prev.open,
            high: selectedQuote.high ?? prev.high,
            low: selectedQuote.low ?? prev.low,
            previous_close: selectedQuote.previous_close ?? prev.previous_close,
            updated_at: selectedQuote.updated_at ?? prev.updated_at,
            last_traded: selectedQuote.last_traded ?? prev.last_traded,
            freshness_status: selectedQuote.freshness_status ?? prev.freshness_status,
            data_source: selectedQuote.data_source ?? prev.data_source,
            no_data: false,
          };
        });
        setBars((prev) =>
          mergeQuoteIntoBars(prev, selectedQuote, selectedSymbol, timeframe.toUpperCase(), periodBaselineRef.current),
        );
        const quoteUpdatedAt = selectedQuote.updated_at;
        if (quoteUpdatedAt) {
          setHistoryMeta((prev) => (prev ? { ...prev, last_updated: quoteUpdatedAt } : prev));
        }
      }

      const checkedIso = batch.checked_at || new Date().toISOString();
      setLastCheckedAt(checkedIso);
      const changedUpdates: Record<string, string> = {};
      const checkedHHMMSS = new Date(checkedIso).toLocaleTimeString("en-GB", {
        timeZone: "Asia/Karachi",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      });
      for (const q of batch.items ?? []) {
        const sym = q.symbol.toUpperCase();
        const prevPrice = prevPricesRef.current.get(sym);
        if (prevPrice !== undefined && Number.isFinite(q.price) && q.price > 0 && q.price !== prevPrice) {
          changedUpdates[sym] = checkedHHMMSS;
        }
        if (Number.isFinite(q.price) && q.price > 0) {
          prevPricesRef.current.set(sym, q.price);
        }
      }
      if (Object.keys(changedUpdates).length > 0) {
        setPriceChangeTimes((prev) => ({ ...prev, ...changedUpdates }));
      }

      if (batch.last_updated) {
        setLastListUpdated(batch.last_updated);
      }
      setListRefreshError(null);
    } catch {
      setListRefreshError(`Could not refresh (${formatTimeHHMM()})`);
    }

    // Refresh chart bars while market is open
    if (schedule.marketIsOpen) {
      try {
        const tfUpper = timeframe.toUpperCase();
        const res = await api.history(selectedSymbol, tfUpper);
        if (res.items && res.items.length > 0) {
          periodBaselineRef.current = createPeriodBaseline(
            selectedSymbol,
            tfUpper,
            res.items,
            res.last_session,
            res.last_session_volume,
          );
          const qForSymbol =
            freshestQuoteRef.current?.symbol?.toUpperCase() === selectedSymbol.toUpperCase()
              ? freshestQuoteRef.current
              : null;
          const nextItems = mergeQuoteIntoBars(
            res.items,
            qForSymbol,
            selectedSymbol,
            tfUpper,
            periodBaselineRef.current,
          );
          setBars((prev) => {
            if (prev.length === nextItems.length && prev.length > 0) {
              const a = prev[prev.length - 1];
              const b = nextItems[nextItems.length - 1];
              if (
                a.timestamp === b.timestamp &&
                a.open === b.open &&
                a.close === b.close &&
                a.high === b.high &&
                a.low === b.low &&
                a.volume === b.volume
              ) {
                return prev;
              }
            }
            return nextItems;
          });
          setHistoryMeta((prev) =>
            prev
              ? {
                  ...prev,
                  last_updated: res.last_updated || prev.last_updated,
                  last_session: res.last_session ?? prev.last_session,
                  last_session_volume: res.last_session_volume ?? prev.last_session_volume,
                  data_quality: res.data_quality ?? prev.data_quality,
                  high_low_note: res.high_low_note ?? prev.high_low_note,
                }
              : null,
          );
        }
      } catch {
        // Error already surfaced above if quotes also failed
      }
    }
  }, [selectedSymbol, timeframe, schedule.marketIsOpen]);

  usePolling(pollLiveData);

  // Debounced market-wide search suggestions strictly for adding to Watchlist
  useEffect(() => {
    const q = addQuery.trim();
    if (!q) {
      setAddSuggestions([]);
      return;
    }
    let active = true;
    const timer = window.setTimeout(() => {
      api
        .stocks(q, "", 8)
        .then((res) => {
          if (active) setAddSuggestions(res.items ?? []);
        })
        .catch(() => {
          if (active) setAddSuggestions([]);
        });
    }, 150);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [addQuery]);

  // Auto-dismiss success feedback banner only; never auto-hide errors
  useEffect(() => {
    if (!wlNotice || wlNotice.kind === "error") return;
    const t = window.setTimeout(() => setWlNotice(null), 3200);
    return () => window.clearTimeout(t);
  }, [wlNotice]);

  // Close sector dropdown when clicking outside
  useEffect(() => {
    if (!sectorMenuOpen) return;
    const onMouseDown = (e: MouseEvent) => {
      if (sectorPickerRef.current && !sectorPickerRef.current.contains(e.target as Node)) {
        setSectorMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    return () => document.removeEventListener("mousedown", onMouseDown);
  }, [sectorMenuOpen]);

  const detailSeqRef = useRef(0);
  const historySeqRef = useRef(0);
  const freshestQuoteRef = useRef<LiveQuoteLike | null>(null);
  const periodBaselineRef = useRef<PeriodVolumeBaseline | null>(null);

  // Load selected stock header detail instantly from cache when available, then revalidate
  const loadSelectedDetail = useCallback(async () => {
    const seq = ++detailSeqRef.current;
    const cached = api.getCachedStock(selectedSymbol);
    if (cached) {
      freshestQuoteRef.current = cached;
      setSelectedDetail(cached);
    } else if (freshestQuoteRef.current?.symbol?.toUpperCase() !== selectedSymbol.toUpperCase()) {
      freshestQuoteRef.current = null;
    }
    try {
      const detail = await api.stock(selectedSymbol);
      if (detailSeqRef.current === seq) {
        freshestQuoteRef.current = detail;
        setSelectedDetail(detail);
        setBars((prev) =>
          mergeQuoteIntoBars(prev, detail, selectedSymbol, timeframeRef.current.toUpperCase(), periodBaselineRef.current),
        );
      }
    } catch {
      if (detailSeqRef.current === seq && !cached) {
        setSelectedDetail(null);
      }
    }
  }, [selectedSymbol]);

  useEffect(() => {
    void loadSelectedDetail();
  }, [loadSelectedDetail]);

  useEffect(() => {
    void api.alerts().then((res) => setAlerts(res.items ?? [])).catch(() => setAlerts([]));
  }, [authToken]);

  useEffect(() => {
    let active = true;
    Promise.all([
      api.stocks(sectorStockQuery, selectedSector === "Any Sector" ? "" : selectedSector, 200),
      api.favorites(),
    ])
      .then(([stocks, favorites]) => {
        if (!active) return;
        const favoriteSet = new Set(favorites.favorite_stocks.map((symbol) => symbol.toUpperCase()));
        setFavoriteStockSymbols(favoriteSet);
        setSectorStockRows((stocks.items ?? []).map((stock) => ({ ...stock, is_favorite: favoriteSet.has(stock.symbol.toUpperCase()) })));
      })
      .catch(() => {
        if (active) setSectorStockRows([]);
      });
    return () => {
      active = false;
    };
  }, [sectorStockQuery, selectedSector]);

  useEffect(() => {
    if (rightPanel !== "notifications") return;
    const symbols = [...new Set(alerts.filter((a) => a.is_active).map((a) => a.symbol))];
    if (!symbols.length) {
      setNotificationPrices({});
      return;
    }
    let active = true;
    api.quotes(symbols).then((res) => {
      if (active) setNotificationPrices(Object.fromEntries((res.items ?? []).map((quote) => [quote.symbol.toUpperCase(), quote.price])));
    }).catch(() => {
      if (active) setNotificationPrices({});
    });
    return () => { active = false; };
  }, [rightPanel, alerts]);

  useEffect(() => {
    let active = true;
    api
      .stockNote(selectedSymbol)
      .then((res) => {
        if (active) setStockNote(res.text);
      })
      .catch(() => {
        if (active) setStockNote("");
      });
    return () => {
      active = false;
    };
  }, [selectedSymbol, authToken]);

  const persistPanelState = useCallback((panel: RightPanel | null, focus: boolean) => {
    rightPanelRef.current = panel;
    focusModeRef.current = focus;
    persistChartVisualSettings(indicatorsRef.current, timeframeRef.current);
  }, [persistChartVisualSettings]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLInputElement || event.target instanceof HTMLTextAreaElement) return;
      if (event.key.toLowerCase() === "f") {
        event.preventDefault();
        setFocusMode((prev) => {
          persistPanelState(rightPanelRef.current, !prev);
          return !prev;
        });
      }
      if (event.key === "Escape" && focusModeRef.current) {
        setFocusMode(false);
        persistPanelState(rightPanelRef.current, false);
        if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [persistPanelState]);

  useEffect(() => {
    document.body.classList.toggle("tv-focus-active", focusMode);
    return () => document.body.classList.remove("tv-focus-active");
  }, [focusMode]);

  const loadHistory = useCallback(async () => {
    const seq = ++historySeqRef.current;
    const tfUpper = timeframe.toUpperCase();
    const cached = api.getCachedHistory(selectedSymbol, tfUpper);
    setChartError("");
    if (cached && cached.items?.length > 0) {
      periodBaselineRef.current = createPeriodBaseline(
        selectedSymbol,
        tfUpper,
        cached.items,
        cached.last_session,
        cached.last_session_volume,
      );
      const qForSymbol =
        freshestQuoteRef.current?.symbol?.toUpperCase() === selectedSymbol.toUpperCase()
          ? freshestQuoteRef.current
          : null;
      setBars(mergeQuoteIntoBars(cached.items, qForSymbol, selectedSymbol, tfUpper, periodBaselineRef.current));
      setHistoryMeta({
        symbol: cached.symbol,
        range: cached.range,
        data_source: cached.data_source,
        last_updated: cached.last_updated,
        last_session: cached.last_session,
        last_session_volume: cached.last_session_volume,
        omitted_bars: cached.omitted_bars,
        high_low_note: cached.high_low_note,
        freshness_status: cached.freshness_status,
        cache_status: cached.cache_status,
        data_quality: cached.data_quality,
      });
      setLoadingChart(false);
    } else {
      periodBaselineRef.current = null;
      setBars([]);
      setLoadingChart(true);
    }
    try {
      const res = await api.history(selectedSymbol, tfUpper);
      if (historySeqRef.current !== seq) return;
      const items = res.items ?? [];
      periodBaselineRef.current = createPeriodBaseline(
        selectedSymbol,
        tfUpper,
        items,
        res.last_session,
        res.last_session_volume,
      );
      const qForSymbol =
        freshestQuoteRef.current?.symbol?.toUpperCase() === selectedSymbol.toUpperCase()
          ? freshestQuoteRef.current
          : null;
      setBars(mergeQuoteIntoBars(items, qForSymbol, selectedSymbol, tfUpper, periodBaselineRef.current));
      setHistoryMeta({
        symbol: res.symbol,
        range: res.range,
        data_source: res.data_source,
        last_updated: res.last_updated,
        last_session: res.last_session,
        last_session_volume: res.last_session_volume,
        omitted_bars: res.omitted_bars,
        high_low_note: res.high_low_note,
        no_data: res.no_data,
        message: res.message,
        freshness_status: res.freshness_status,
        cache_status: res.cache_status,
        data_quality: res.data_quality,
      });
    } catch (err) {
      if (historySeqRef.current !== seq) return;
      if (!cached) {
        setChartError(err instanceof Error ? err.message : `Failed to load chart data for ${selectedSymbol}.`);
        setBars([]);
      }
    } finally {
      if (historySeqRef.current === seq) {
        setLoadingChart(false);
      }
    }
  }, [selectedSymbol, timeframe]);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory]);

  // Background preload popular & watchlist stocks when idle so switching stocks feels instant
  useEffect(() => {
    const timer = window.setTimeout(() => {
      const popular = [DEFAULT_CHART_SYMBOL, "OGDC", "UBL", "HBL", "MCB", "PPL", "HUBC", "LUCK", "TPLT"];
      const wlSyms = watchlistStocksRef.current.slice(0, 8).map((s) => s.symbol);
      void api.preloadPopularStocks([...wlSyms, ...popular], timeframe);
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [watchlistStocks.length, timeframe]);

  const selectStock = (sym: string) => {
    const upper = sym.toUpperCase();
    api.prefetchStock(upper, isKse100Symbol(upper) && ["5M", "15M", "1H", "4H"].includes(timeframe.toUpperCase()) ? "1D" : timeframe);
    if (isKse100Symbol(upper) && ["5M", "15M", "1H", "4H"].includes(timeframe.toUpperCase())) {
      setTimeframe("1D");
    }
    setSelectedSymbol(upper);
    setLastViewedSymbol(upper);
    lastViewedSymbolRef.current = upper;
    setSearchParams({ symbol: upper }, { replace: true });
    persistAppSettingPatch({ lastViewedSymbol: upper }, "chart lastViewedSymbol");
    // Persist current chart visual settings (incl. RSI pane height) on every stock change
    persistChartVisualSettings(indicators, timeframe, { rsiHeightRatio });
  };

  const handleSelectSector = useCallback(
    (nextSector: string) => {
      setSelectedSector(nextSector);
      selectedSectorRef.current = nextSector;
      persistAppSettingPatch({ lastSector: nextSector }, "chart lastSector");
    },
    [persistAppSettingPatch],
  );

  const handleSetOpenChartWith = useCallback(
    (mode: OpenChartWithOption) => {
      setOpenChartWith(mode);
      openChartWithRef.current = mode;
      persistAppSettingPatch({ openChartWith: mode }, "chart default openChartWith");
    },
    [persistAppSettingPatch],
  );

  const favoriteSectorSet = useMemo(() => new Set(favoriteSectors), [favoriteSectors]);

  const orderedSectorOptions = useMemo(() => {
    const rest = ALL_SECTOR_OPTIONS.filter(
      (sec) => sec !== "Any Sector" && !favoriteSectorSet.has(sec),
    );
    return ["Any Sector", ...favoriteSectors, ...rest];
  }, [favoriteSectors, favoriteSectorSet]);

  const handleToggleFavoriteSector = useCallback(
    (sectorName: string) => {
      if (sectorName === "Any Sector") return;
      const prevFavs = favoriteSectorsRef.current;
      const exists = prevFavs.includes(sectorName);
      const nextFavs = exists
        ? prevFavs.filter((s) => s !== sectorName)
        : [...prevFavs, sectorName];
      favoriteSectorsRef.current = nextFavs;
      setFavoriteSectors(nextFavs);
      void saveWithRetry(
        `sector star ${sectorName}`,
        () => api.toggleFavoriteSector(sectorName, !exists),
        {
          onSaved: (res) => {
            const confirmed = res.favorite_sectors ?? nextFavs;
            favoriteSectorsRef.current = confirmed;
            setFavoriteSectors(confirmed);
            localStorage.setItem(favoriteSectorsStorageKey(), JSON.stringify(confirmed));
          },
        },
      ).catch(() => {
        favoriteSectorsRef.current = prevFavs;
        setFavoriteSectors(prevFavs);
      });
    },
    [],
  );

  const savedSymbolSet = useMemo(
    () => new Set(watchlistStocks.map((s) => s.symbol.toUpperCase())),
    [watchlistStocks],
  );

  async function handleAddWatchlist(symbolToAdd: string) {
    const normalized = symbolToAdd.trim().toUpperCase();
    if (!normalized) return;

    // Duplicate click / double add never removes an existing stock
    if (savedSymbolSet.has(normalized)) {
      setWlNotice({ kind: "success", text: `${normalized} is already in your watchlist.` });
      setAddQuery("");
      setAddSuggestions([]);
      return;
    }

    if (pendingAddSymbolsRef.current.has(normalized)) return;
    pendingAddSymbolsRef.current.add(normalized);
    setAddingBusy(true);
    setWlNotice(null);

    const previewStock = addSuggestions.find((s) => s.symbol.toUpperCase() === normalized);

    try {
      const res = await api.addWatchlist(normalized);
      let addedStock: Stock | undefined = res.stock;
      if (!addedStock) {
        try {
          addedStock = await api.stock(normalized);
        } catch {
          addedStock = previewStock;
        }
      }
      if (addedStock) {
        const finalStock = { ...addedStock, unsaved: false };
        setWatchlistStocks((prev) => {
          const existingIdx = prev.findIndex((s) => s.symbol.toUpperCase() === normalized);
          if (existingIdx >= 0) {
            return prev.map((s, idx) => (idx === existingIdx ? finalStock : s));
          }
          return [...prev, finalStock];
        });
      }
      setWlNotice({ kind: "success", text: res.message || `${normalized} added to watchlist.` });
      setAddQuery("");
      setAddSuggestions([]);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setWlNotice({ kind: "success", text: `${normalized} is already in your watchlist.` });
        setAddQuery("");
        setAddSuggestions([]);
      } else {
        const errMsg = err instanceof Error ? err.message : `Could not add ${normalized}.`;
        // If DB write failed (not a 404 nonexistent symbol), show clear error and do NOT silently drop it from screen
        if (!(err instanceof ApiError && err.status === 404) && previewStock) {
          setWatchlistStocks((prev) =>
            prev.some((s) => s.symbol.toUpperCase() === normalized)
              ? prev
              : [...prev, { ...previewStock, unsaved: true }],
          );
          setWlNotice({ kind: "error", text: `Database save failed for ${normalized}: ${errMsg}` });
        } else {
          setWlNotice({ kind: "error", text: errMsg });
        }
      }
    } finally {
      pendingAddSymbolsRef.current.delete(normalized);
      setAddingBusy(pendingAddSymbolsRef.current.size > 0);
    }
  }

  async function handleRemoveWatchlist(symbolToRemove: string) {
    const normalized = symbolToRemove.trim().toUpperCase();
    setWlNotice(null);
    const localItem = watchlistStocksRef.current.find((s) => s.symbol.toUpperCase() === normalized);
    if (localItem?.unsaved) {
      setWatchlistStocks((prev) => prev.filter((s) => s.symbol.toUpperCase() !== normalized));
      setWlNotice({ kind: "success", text: `${normalized} removed.` });
      return;
    }
    try {
      const res = await api.removeWatchlist(normalized);
      setWatchlistStocks((prev) => prev.filter((s) => s.symbol.toUpperCase() !== normalized));
      setWlNotice({ kind: "success", text: res.message || `${normalized} removed.` });
    } catch (err) {
      setWlNotice({
        kind: "error",
        text: err instanceof Error ? err.message : `Could not remove ${normalized}.`,
      });
    }
  }

  async function handleToggleFavorite(symbolToToggle: string, currentFavorite: boolean) {
    const nextFav = !currentFavorite;
    setWatchlistStocks((prev) =>
      prev.map((s) => (s.symbol === symbolToToggle ? { ...s, is_favorite: nextFav } : s)),
    );
    try {
      const res = await saveWithRetry(
        `watchlist favorite ${symbolToToggle}`,
        () => api.toggleWatchlistFavorite(symbolToToggle, nextFav),
        {
          onSaved: (saved) => {
            setWatchlistStocks((prev) =>
              prev.map((s) => (s.symbol === symbolToToggle ? { ...s, is_favorite: saved.is_favorite } : s)),
            );
          },
        },
      );
      return res;
    } catch (err) {
      setWatchlistStocks((prev) =>
        prev.map((s) => (s.symbol === symbolToToggle ? { ...s, is_favorite: currentFavorite } : s)),
      );
      setWlNotice({
        kind: "error",
        text: `Save failed: ${formatSaveErrorReason(err)}`,
      });
    }
  }

  const screenerResult = useMemo(() => {
    try {
      const email = localStorage.getItem("psa_email")?.trim().toLowerCase() || "guest";
      const raw = localStorage.getItem(`psa_screener_results_v1:${email}`);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed || !Array.isArray(parsed.symbols)) return null;
      return parsed as { symbols: string[]; summary: string; count: number; updatedAt: number };
    } catch {
      return null;
    }
  }, [activeGroupId, screenerTabActive]);

  // Arrow-key navigation in Screener tab
  useEffect(() => {
    if (!screenerTabActive || !screenerResult?.symbols?.length) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      const syms = screenerResult.symbols;
      const idx = syms.findIndex((s) => s.toUpperCase() === (selectedSymbol || "").toUpperCase());
      let next = idx;
      if (e.key === "ArrowDown") next = Math.min(syms.length - 1, (idx < 0 ? 0 : idx + 1));
      else next = Math.max(0, (idx < 0 ? 0 : idx - 1));
      selectStock(syms[next]);
      e.preventDefault();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [screenerTabActive, screenerResult, selectedSymbol]);

  // Reset list filters when switching to any non-All-Saved tab so stocks are not hidden
  useEffect(() => {
    if (activeGroup || screenerTabActive) {
      setSelectedSector("Any Sector");
      setShowFavoritesOnly(false);
    }
  }, [activeGroupId, screenerTabActive]);

  // Ensure stocks assigned to any Watchlist Group always have quote data even if not in All Saved
  useEffect(() => {
    if (watchlistGroups.length === 0) return;
    const known = new Set<string>([
      ...watchlistStocks.map((s) => s.symbol.toUpperCase()),
      ...catalogStocks.map((s) => s.symbol.toUpperCase()),
      ...sectorStockRows.map((s) => s.symbol.toUpperCase()),
    ]);
    const hasMissingGroupSym = watchlistGroups.some((grp) =>
      grp.symbols.some((s) => !known.has(s.toUpperCase())),
    );
    if (!hasMissingGroupSym) return;
    let active = true;
    api
      .stocks("", "", 1000)
      .then((res) => {
        if (active && Array.isArray(res.items)) {
          setCatalogStocks(res.items);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [watchlistGroups, watchlistStocks, catalogStocks, sectorStockRows]);

  const favoritesCount = useMemo(
    () => watchlistStocks.filter((stk) => Boolean(stk.is_favorite)).length,
    [watchlistStocks],
  );

  const sectorSavedCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const sec of ALL_SECTOR_OPTIONS) {
      counts[sec] =
        sec === "Any Sector"
          ? watchlistStocks.length
          : watchlistStocks.filter((stk) => matchesWatchlistSector(stk.sector, sec)).length;
    }
    return counts;
  }, [watchlistStocks]);

  // Filter Watchlist / active Group; resolve group stocks cleanly from saved or catalog rows; Favourites on top
  const activeGroup = useMemo(
    () => watchlistGroups.find((g) => g.id === activeGroupId) ?? null,
    [watchlistGroups, activeGroupId],
  );

  const filteredWatchlist = useMemo(() => {
    const bySymbol = new Map<string, Stock & { unsaved?: boolean }>();
    for (const s of catalogStocks) bySymbol.set(s.symbol.toUpperCase(), s);
    for (const s of sectorStockRows) bySymbol.set(s.symbol.toUpperCase(), s);
    for (const s of watchlistStocks) bySymbol.set(s.symbol.toUpperCase(), s);

    const sourceList: Array<Stock & { unsaved?: boolean }> = screenerTabActive && screenerResult
      ? screenerResult.symbols.map((sym) => {
          const upper = sym.toUpperCase();
          const found = bySymbol.get(upper);
          if (found) {
            return { ...found, is_favorite: Boolean(found.is_favorite) || favoriteStockSymbols.has(upper) };
          }
          return {
            symbol: upper,
            name: upper,
            sector: "Unknown",
            price: 0,
            change_pct: 0,
            volume: null,
            market_cap: null,
            dividend_yield: null,
            is_favorite: favoriteStockSymbols.has(upper),
            data_source: "PSX_LENS",
          };
        })
      : activeGroup
      ? activeGroup.symbols.map((sym) => {
          const upper = sym.toUpperCase();
          const found = bySymbol.get(upper);
          if (found) {
            return {
              ...found,
              is_favorite: Boolean(found.is_favorite) || favoriteStockSymbols.has(upper),
            };
          }
          return {
            symbol: upper,
            name: upper,
            sector: "Unknown",
            price: 0,
            change_pct: 0,
            volume: null,
            market_cap: null,
            dividend_yield: null,
            is_favorite: favoriteStockSymbols.has(upper),
            data_source: "PSX_LENS",
          };
        })
      : watchlistStocks;

    const matching = sourceList.filter((stk) => {
      if (showFavoritesOnly && !stk.is_favorite) return false;
      return matchesWatchlistSector(stk.sector, selectedSector);
    });
    return [...matching].sort((a, b) => Number(Boolean(b.is_favorite)) - Number(Boolean(a.is_favorite)));
  }, [watchlistStocks, catalogStocks, sectorStockRows, favoriteStockSymbols, selectedSector, showFavoritesOnly, activeGroup]);

  function cacheSymbolSnapshot(stk: Stock | undefined) {
    if (!stk || !stk.symbol) return;
    const upper = stk.symbol.toUpperCase();
    setCatalogStocks((prev) => {
      if (prev.some((p) => p.symbol.toUpperCase() === upper)) return prev;
      return [...prev, stk];
    });
  }

  async function handleToggleStockInGroup(group: WatchlistGroup, symbolToToggle: string) {
    const normalized = symbolToToggle.trim().toUpperCase();
    if (!normalized) return;
    const inGroup = group.symbols.some((s) => s.toUpperCase() === normalized);
    const preview =
      addSuggestions.find((s) => s.symbol.toUpperCase() === normalized) ??
      sectorStockRows.find((s) => s.symbol.toUpperCase() === normalized) ??
      catalogStocks.find((s) => s.symbol.toUpperCase() === normalized);
    if (!inGroup) {
      if (preview) {
        cacheSymbolSnapshot(preview);
      } else if (!watchlistStocksRef.current.some((s) => s.symbol.toUpperCase() === normalized)) {
        void api.stock(normalized).then((det) => cacheSymbolSnapshot(det)).catch(() => {});
      }
    }
    try {
      const res = await saveWithRetry(
        `watchlist group stock ${normalized}`,
        () =>
          inGroup
            ? api.removeStockFromWatchlistGroup(group.id, normalized)
            : api.addStockToWatchlistGroup(group.id, normalized),
        {
          onSaved: (saved) => {
            setWatchlistGroups((prev) => prev.map((g) => (g.id === group.id ? saved.item : g)));
          },
        },
      );
      setWlNotice({ kind: "success", text: res.message });
    } catch (err) {
      setWlNotice({ kind: "error", text: `Save failed: ${formatSaveErrorReason(err)}` });
    }
  }

  async function handleAddStockToActiveGroup(group: WatchlistGroup, symbolToAdd: string) {
    const normalized = symbolToAdd.trim().toUpperCase();
    if (!normalized) return;
    if (group.symbols.some((s) => s.toUpperCase() === normalized)) {
      setWlNotice({ kind: "success", text: `${normalized} is already in ${group.name}.` });
      setAddQuery("");
      setAddSuggestions([]);
      return;
    }
    setAddingBusy(true);
    try {
      await handleToggleStockInGroup(group, normalized);
      setAddQuery("");
      setAddSuggestions([]);
    } finally {
      setAddingBusy(false);
    }
  }

  async function handleCreateGroup() {
    const clean = newGroupName.trim();
    if (!clean) return;
    try {
      const res = await saveWithRetry(
        `create watchlist group ${clean}`,
        () => api.createWatchlistGroup(clean, []),
        {
          onSaved: (saved) => {
            setWatchlistGroups((prev) => [...prev, saved.item]);
            setActiveGroupId(saved.item.id);
            setNewGroupName("");
            setShowGroupCreate(false);
          },
        },
      );
      setWlNotice({ kind: "success", text: res.message });
    } catch (err) {
      setWlNotice({ kind: "error", text: `Save failed: ${formatSaveErrorReason(err)}` });
    }
  }

  async function handleCreateGroupWithStock(name: string, symbolToAdd: string) {
    const clean = name.trim();
    const normalized = symbolToAdd.trim().toUpperCase();
    if (!clean) return;
    try {
      const res = await saveWithRetry(
        `create watchlist group ${clean}`,
        () => api.createWatchlistGroup(clean, normalized ? [normalized] : []),
        {
          onSaved: (saved) => {
            setWatchlistGroups((prev) => [...prev, saved.item]);
          },
        },
      );
      setWlNotice({ kind: "success", text: res.message });
    } catch (err) {
      setWlNotice({ kind: "error", text: `Save failed: ${formatSaveErrorReason(err)}` });
    }
  }

  async function handleSaveScreenerAsGroup() {
    if (!screenerResult?.symbols?.length) return;
    const name = window.prompt("Name for the new group (snapshot of screener results):");
    if (!name || !name.trim()) return;
    const clean = name.trim();
    try {
      const res = await saveWithRetry(
        `create watchlist group ${clean}`,
        () => api.createWatchlistGroup(clean, screenerResult.symbols.map((s) => s.toUpperCase())),
        {
          onSaved: (saved) => {
            setWatchlistGroups((prev) => [...prev, saved.item]);
          },
        },
      );
      setWlNotice({ kind: "success", text: res.message });
    } catch (err) {
      setWlNotice({ kind: "error", text: `Save failed: ${formatSaveErrorReason(err)}` });
    }
  }

  async function handleRenameGroup(group: WatchlistGroup, nextNameRaw: string) {
    const nextName = nextNameRaw.trim();
    if (!nextName || nextName === group.name) {
      setEditingGroupId(null);
      setEditingGroupName("");
      return;
    }
    try {
      const res = await saveWithRetry(
        `rename watchlist group ${group.id}`,
        () => api.updateWatchlistGroup(group.id, { name: nextName }),
        {
          onSaved: (saved) => {
            setWatchlistGroups((prev) => prev.map((g) => (g.id === group.id ? saved.item : g)));
            setEditingGroupId(null);
            setEditingGroupName("");
          },
        },
      );
      setWlNotice({ kind: "success", text: res.message });
    } catch (err) {
      setWlNotice({ kind: "error", text: `Save failed: ${formatSaveErrorReason(err)}` });
    }
  }

  async function handleDeleteGroup(group: WatchlistGroup) {
    try {
      const res = await saveWithRetry(
        `delete watchlist group ${group.id}`,
        () => api.deleteWatchlistGroup(group.id),
        {
          onSaved: () => {
            setWatchlistGroups((prev) => prev.filter((g) => g.id !== group.id));
            if (activeGroupId === group.id) setActiveGroupId(null);
            if (editingGroupId === group.id) {
              setEditingGroupId(null);
              setEditingGroupName("");
            }
          },
        },
      );
      setWlNotice({ kind: "success", text: res.message });
    } catch (err) {
      setWlNotice({ kind: "error", text: `Save failed: ${formatSaveErrorReason(err)}` });
    }
  }

  // Resolve current stock header quote + change
  const activeStock = useMemo(() => {
    if (selectedDetail && selectedDetail.symbol === selectedSymbol) {
      const chg =
        selectedDetail.change ?? round2(selectedDetail.price * (selectedDetail.change_pct / 100));
      return {
        symbol: selectedDetail.symbol,
        name: selectedDetail.name,
        price: selectedDetail.price,
        change: chg,
        change_pct: selectedDetail.change_pct,
        no_data: selectedDetail.no_data,
        freshness_status: selectedDetail.freshness_status,
      };
    }
    if (isKse100Symbol(selectedSymbol) && kse100Quote) {
      const chg = kse100Quote.change ?? 0;
      return {
        symbol: DEFAULT_CHART_SYMBOL,
        name: DEFAULT_CHART_NAME,
        price: kse100Quote.price,
        change: chg,
        change_pct: kse100Quote.change_pct,
        no_data: kse100Quote.no_data,
        freshness_status: kse100Quote.freshness_status,
      };
    }
    const inWl = watchlistStocks.find((s) => s.symbol === selectedSymbol);
    if (inWl) {
      const chg = inWl.change ?? round2(inWl.price * (inWl.change_pct / 100));
      return {
        symbol: inWl.symbol,
        name: inWl.name,
        price: inWl.price,
        change: chg,
        change_pct: inWl.change_pct,
        no_data: inWl.no_data,
        freshness_status: inWl.freshness_status,
      };
    }
    const lastBar = bars[bars.length - 1];
    const prevBar = bars[bars.length - 2];
    const close = lastBar?.close ?? 0;
    const prev = prevBar?.close ?? lastBar?.open ?? close;
    const diff = close - prev;
    const pct = prev > 0 ? (diff / prev) * 100 : 0;
    return {
      symbol: selectedSymbol,
      name: isKse100Symbol(selectedSymbol) ? DEFAULT_CHART_NAME : selectedSymbol,
      price: close,
      change: diff,
      change_pct: pct,
      no_data: false,
      freshness_status: undefined,
    };
  }, [selectedDetail, kse100Quote, watchlistStocks, selectedSymbol, bars]);

  const handleAddMa = () => {
    const usedLengths = new Set(indicators.mas.map((m) => m.length));
    const nextPreset = MA_PRESETS.find((p) => !usedLengths.has(p.length)) ?? {
      length: 10 + indicators.mas.length * 10,
      color: MA_PRESETS[indicators.mas.length % MA_PRESETS.length].color,
    };
    const id = `ma-${Date.now()}`;
    const next: ChartIndicatorsState = {
      ...indicators,
      mas: [
        ...indicators.mas,
        {
          id,
          length: nextPreset.length,
          source: "close",
          type: "SMA",
          offset: 0,
          color: nextPreset.color,
          lineWidth: 2,
          lineStyle: "solid",
          visible: true,
        },
      ],
    };
    setIndicators(next);
    persistChartVisualSettings(next, timeframe);
  };

  const handleRemoveMa = (id: string) => {
    const next: ChartIndicatorsState = {
      ...indicators,
      mas: indicators.mas.filter((m) => m.id !== id),
    };
    setIndicators(next);
    persistChartVisualSettings(next, timeframe);
  };

  const handleToggleIndicator = (kind: "bollinger" | "rsi" | "volume", enabled: boolean) => {
    const next: ChartIndicatorsState = {
      ...indicators,
      [kind]: { ...indicators[kind], enabled },
    };
    setIndicators(next);
    persistChartVisualSettings(next, timeframe);
  };

  const handleSelectTimeframe = (tf: string) => {
    // Debounce to avoid rapid re-fetches
    if ((window as any).__tfTimer) clearTimeout((window as any).__tfTimer);
    (window as any).__tfTimer = setTimeout(() => {
      setTimeframe(tf);
      persistChartVisualSettings(indicators, tf, { rsiHeightRatio });
    }, 300);
  };

  const handleUpdateIndicators = (next: ChartIndicatorsState) => {
    setIndicators(next);
    persistChartVisualSettings(next, timeframe);
  };

  const handleOpenGlobalSettings = () => {
    setSettingsTarget({ kind: "chart" });
  };

  const handleToggleLogScale = (enabled: boolean) => {
    setLogScale(enabled);
    logScaleRef.current = enabled;
    persistChartVisualSettings(indicatorsRef.current, timeframeRef.current, { logScale: enabled });
  };

  const handlePaneHeightChange = useCallback(
    (nextRatio: number) => {
      setRsiHeightRatio(nextRatio);
      rsiHeightRatioRef.current = nextRatio;
      persistChartVisualSettings(indicatorsRef.current, timeframeRef.current, {
        rsiHeightRatio: nextRatio,
      });
    },
    [persistChartVisualSettings],
  );

  const handleResetLayout = useCallback(() => {
    setRsiHeightRatio(DEFAULT_RSI_HEIGHT_RATIO);
    rsiHeightRatioRef.current = DEFAULT_RSI_HEIGHT_RATIO;
    persistChartVisualSettings(indicatorsRef.current, timeframeRef.current, {
      rsiHeightRatio: DEFAULT_RSI_HEIGHT_RATIO,
    });
  }, [persistChartVisualSettings]);

  const isPositive = activeStock.change >= 0;

  const sourceUpdatedLabel = lastListUpdated
    ? new Date(lastListUpdated).toLocaleTimeString("en-GB", {
        timeZone: "Asia/Karachi",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      })
    : "--:--:--";
  const checkedAtLabel = lastCheckedAt
    ? new Date(lastCheckedAt).toLocaleTimeString("en-GB", {
        timeZone: "Asia/Karachi",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      })
    : "--:--:--";
  const sourceDateStr = lastListUpdated
    ? new Date(lastListUpdated).toLocaleDateString("en-CA", { timeZone: "Asia/Karachi" })
    : null;
  const todayPktStr = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Karachi" });
  const sourceStaleMs = lastListUpdated ? Date.now() - new Date(lastListUpdated).getTime() : 0;
  const isSourceStale =
    schedule.dataSourceUnavailable ||
    selectedDetail?.freshness_status === "UNAVAILABLE" ||
    (schedule.marketIsOpen &&
      lastListUpdated !== null &&
      ((sourceDateStr !== null && sourceDateStr < todayPktStr) || sourceStaleMs > 5 * 60 * 1000));
  const chartStatusTime = lastListUpdated ?? selectedDetail?.updated_at ?? schedule.lastUpdated;

  return (
    <div className={`tv-workspace ${rightPanel ? "tv-panel-open" : "tv-panel-closed"} ${focusMode ? "tv-focus-mode" : ""}`}>
      {/* Main Chart Column (Left) */}
      <section className="tv-main-column">
        {/* Top Toolbar matching TradingView Light Theme - Single Compact Line (max 38px) */}
        <header className="tv-toolbar">
          <div className="tv-toolbar-left">
            <h1 className="tv-sym-h1">{formatChartDisplaySymbol(activeStock.symbol)}</h1>
            <span className="tv-company-meta">
              {activeStock.name} · {timeframe} · PSX
            </span>
            <div className="tv-price-inline">
              {loadingChart && activeStock.price <= 0 ? (
                <strong className="tv-live-price">—</strong>
              ) : activeStock.no_data ? (
                <>
                  <strong className="tv-live-price">No data</strong>
                  <span className="tv-price-change">—</span>
                </>
              ) : hasNoQuoteData(activeStock) ? (
                <strong className="tv-live-price">—</strong>
              ) : (
                <>
                  <strong className="tv-live-price">{formatNumber(activeStock.price)}</strong>
                  <span className={`tv-price-change ${isPositive ? "tv-up" : "tv-down"}`}>
                    {isPositive ? "+" : ""}
                    {activeStock.change.toFixed(2)} ({isPositive ? "+" : ""}
                    {activeStock.change_pct.toFixed(2)}%)
                  </span>
                </>
              )}
            </div>
            {(listRefreshError || isSourceStale) && (
              <span className="tv-wl-error-chip" title={listRefreshError || formatDataUnavailableLabel(chartStatusTime)}>
                {listRefreshError || formatDataUnavailableLabel(chartStatusTime)}
              </span>
            )}
            {!listRefreshError &&
              !isSourceStale &&
              Boolean(historyMeta?.data_quality?.missing_recent_sessions?.length) && (
                <span
                  className="tv-wl-error-chip"
                  title={`Missing recent session(s): ${historyMeta?.data_quality?.missing_recent_sessions?.join(", ")}`}
                >
                  {`Incomplete: ${historyMeta?.data_quality?.missing_recent_sessions?.length} gap`}
                </span>
              )}
            {(timeframe === "1H" || timeframe === "4H") &&
              !listRefreshError &&
              !isSourceStale &&
              historyMeta?.data_quality?.partial_coverage &&
              bars.length > 0 && (
                <span
                  className="tv-wl-closed-chip"
                  style={{ fontSize: "11px", color: "#94a3b8", marginLeft: "6px" }}
                  title={`${historyMeta.high_low_note || ""} Coverage: ${historyMeta.data_quality.coverage_pct ?? 0}% (${historyMeta.data_quality.complete_candles ?? 0} multi-tick, ${historyMeta.data_quality.single_tick_candles ?? 0} single-snapshot, ${historyMeta.data_quality.missing_session_buckets ?? 0} omitted session buckets). RSI(14) requires 14 bars to warm up.`}
                >
                  {`Coverage: ${historyMeta.data_quality.coverage_pct ?? 0}% (${bars.length} bars · ${historyMeta.data_quality.days_covered ?? 0}d)`}
                </span>
              )}
            {!listRefreshError && !isSourceStale && !schedule.marketIsOpen && (
              <span
                className="tv-wl-closed-chip"
                style={{ fontSize: "11px", color: "#64748b", marginLeft: "6px" }}
                title={historyMeta?.high_low_note || undefined}
              >
                {formatMarketClosedLabel(chartStatusTime)}
              </span>
            )}
          </div>

          <div className="tv-toolbar-right">
            <div className="tv-open-with-toggle" role="group" aria-label="Open chart with">
              <span className="tv-open-with-label">Open:</span>
              <button
                type="button"
                className={`tv-open-with-btn ${openChartWith === "kse100" ? "active" : ""}`}
                onClick={() => handleSetOpenChartWith("kse100")}
                title="Open Chart page with KSE-100 Index by default"
              >
                KSE-100
              </button>
              <button
                type="button"
                className={`tv-open-with-btn ${openChartWith === "last" ? "active" : ""}`}
                onClick={() => handleSetOpenChartWith("last")}
                title="Open Chart page with your last viewed stock"
              >
                Last
              </button>
            </div>
            <button
              type="button"
              className={`tv-action-btn ${focusMode ? "active" : ""}`}
              onClick={() => {
                const next = !focusMode;
                setFocusMode(next);
                persistPanelState(rightPanelRef.current, next);
                const el = document.querySelector(".tv-workspace") as HTMLElement | null;
                if (next && el && document.fullscreenEnabled) {
                  el.requestFullscreen?.().catch(() => {});
                } else if (!next && document.fullscreenElement) {
                  document.exitFullscreen?.().catch(() => {});
                }
              }}
              title={focusMode ? "Exit Focus (Esc)" : "Enter Focus (F)"}
            >
              <Focus size={12} />
              <span>{focusMode ? "Exit focus" : "Focus"}</span>
            </button>
            <nav className="tv-timeframe-bar" aria-label="Chart timeframes">
              {TIMEFRAMES.map((tf) => (
                <button
                  key={tf}
                  type="button"
                  className={`tv-tf-btn ${timeframe === tf ? "active" : ""}`}
                  onMouseEnter={() => api.prefetchStock(selectedSymbol, tf)}
                  onClick={() => handleSelectTimeframe(tf)}
                >
                  {tf}
                </button>
              ))}
            </nav>
            <select
              value={chartType}
              onChange={(e) => setChartType(e.target.value as "candles" | "line")}
              title="Chart type"
              className="tv-chart-type-select"
            >
              <option value="candles">Candles</option>
              <option value="line">Line</option>
            </select>

            <div className="tv-toolbar-actions">
              <button
                type="button"
                className={`tv-action-btn ${showIndicatorsMenu ? "active" : ""}`}
                onClick={() => setShowIndicatorsMenu(true)}
              >
                <span>Indicators</span>
                <ChevronDown size={12} />
              </button>
              <button
                type="button"
                className="tv-action-btn"
                onClick={handleResetLayout}
                title="Reset layout to default pane proportions"
              >
                <RotateCcw size={12} />
                <span>Reset layout</span>
              </button>
              <button
                type="button"
                className="tv-action-btn"
                onClick={handleOpenGlobalSettings}
                title="Open Chart Settings"
              >
                <SlidersHorizontal size={12} />
                <span>Settings</span>
              </button>
            </div>
          </div>
        </header>

        {/* Chart Body */}
        <div className="tv-chart-host-wrap">
          {loadingChart && bars.length === 0 ? (
            <div className="tv-chart-state tv-chart-skeleton">
              <div className="psa-skel-row">
                <span className="psa-skel-bar" style={{ width: 90, height: 14 }} />
                <span className="psa-skel-bar" style={{ width: 140, height: 14 }} />
              </div>
              <div className="psa-skel-candles">
                <span className="psa-skel-bar" style={{ height: "42%" }} />
                <span className="psa-skel-bar" style={{ height: "68%" }} />
                <span className="psa-skel-bar" style={{ height: "54%" }} />
                <span className="psa-skel-bar" style={{ height: "78%" }} />
                <span className="psa-skel-bar" style={{ height: "61%" }} />
                <span className="psa-skel-bar" style={{ height: "85%" }} />
                <span className="psa-skel-bar" style={{ height: "72%" }} />
              </div>
              <LoadingState label={`Loading ${selectedSymbol} ${timeframe} market chart…`} />
            </div>
          ) : chartError && bars.length === 0 ? (
            <div className="tv-chart-state">
              <p className="tv-error-msg">{chartError}</p>
              <button type="button" className="tv-btn-primary" onClick={() => void loadHistory()}>
                Retry
              </button>
            </div>
          ) : bars.length === 0 ? (
            <div className="tv-chart-state">
              <p className="tv-error-msg">
                {historyMeta?.message ||
                  (isKse100Symbol(selectedSymbol)
                    ? "No data available for KSE-100"
                    : `No historical price data available for ${selectedSymbol}.`)}
              </p>
              {(isKse100Symbol(selectedSymbol) || historyMeta?.no_data) && timeframe !== "1D" && (
                <button
                  type="button"
                  className="tv-btn-primary"
                  onClick={() => handleSelectTimeframe("1D")}
                >
                  {isKse100Symbol(selectedSymbol)
                    ? "Switch to 1D Daily (Real KSE-100 Data)"
                    : "Switch to 1D Daily (Verified OHLCV)"}
                </button>
              )}
            </div>
          ) : (
            <Suspense fallback={<div className="tv-chart-state"><LoadingState label={`Loading ${selectedSymbol} ${timeframe} chart…`} /></div>}>
              <TradingViewChart
                symbol={selectedSymbol}
                timeframe={timeframe}
                bars={bars}
                indicators={indicators}
                 logScale={logScale}
                 chartType={chartType}
                rsiHeightRatio={rsiHeightRatio}
                onPaneHeightChange={handlePaneHeightChange}
                onResetLayout={handleResetLayout}
                onUpdateIndicators={handleUpdateIndicators}
                onOpenSettings={setSettingsTarget}
                onRemoveMa={handleRemoveMa}
                onToggleIndicator={handleToggleIndicator}
                onToggleFocus={() => {
                  const next = !focusMode;
                  setFocusMode(next);
                  persistPanelState(rightPanelRef.current, next);
                  const el = document.querySelector(".tv-workspace") as HTMLElement | null;
                  if (next && el && document.fullscreenEnabled) {
                    el.requestFullscreen?.().catch(() => {});
                  } else if (!next && document.fullscreenElement) {
                    document.exitFullscreen?.().catch(() => {});
                  }
                }}
              />
            </Suspense>
          )}
        </div>
      </section>

      {/* Right Edge Tool Panels */}
      {!focusMode && (
        <aside className="tv-right-rail" aria-label="Chart panels">
          {([
            ["watchlist", "Watchlist", <Star size={15} />],
            ["sectors", "Sectors and stocks", <Layers3 size={15} />],
            ["alerts", "Alerts", <Bell size={15} />],
            ["notifications", "Notifications", <BellRing size={15} />],
            ["info", "Stock info", <Info size={15} />],
            ["notes", "Notes", <NotebookPen size={15} />],
          ] as const).map(([panel, label, icon]) => (
            <button
              key={panel}
              type="button"
              className={`tv-right-rail-btn ${rightPanel === panel ? "active" : ""}`}
              title={label}
              aria-label={label}
              onClick={() => {
                const next = rightPanel === panel ? null : panel;
                setRightPanel(next);
                persistPanelState(next, focusMode);
              }}
            >
              {icon}
            </button>
          ))}
        </aside>
      )}

      {rightPanel === "watchlist" && !focusMode && (
      <aside className="tv-watchlist-sidebar" aria-label="My Watchlist">
        <div className="tv-wl-header">
          <span className="tv-wl-title">{activeGroup ? `GROUP · ${activeGroup.name.toUpperCase()}` : "WATCHLIST"}</span>
          <span className="tv-wl-count">
            {activeGroup
              ? activeGroup.symbols.length
              : selectedSector === "Any Sector" && !showFavoritesOnly
              ? watchlistStocks.length
              : `${filteredWatchlist.length} / ${watchlistStocks.length}`}
          </span>
        </div>

        <div className={`tv-wl-status-meta ${listRefreshError || isSourceStale ? "is-error" : ""}`}>
          {listRefreshError || isSourceStale ? (
            <div style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
              <span>{formatDataUnavailableLabel(chartStatusTime)}</span>
              {listRefreshError && <span style={{ fontSize: "10px", opacity: 0.78 }}>{listRefreshError}</span>}
            </div>
          ) : !schedule.marketIsOpen ? (
            <div style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
              <span>{formatMarketClosedLabel(chartStatusTime)}</span>
              <span style={{ fontSize: "10px", opacity: 0.78 }}>
                Last close check at {checkedAtLabel} PKT ({sourceUpdatedLabel} PKT)
              </span>
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
              <span>Last updated: {sourceUpdatedLabel} PKT</span>
              <span style={{ fontSize: "10px", opacity: 0.78 }}>Checked at {checkedAtLabel}</span>
            </div>
          )}
        </div>

        {/* Find & Add Stock Bar (adds to active group when viewing a group, or All Saved otherwise) */}
        <div className="tv-wl-add-wrap">
          <div className="tv-wl-add-bar">
            <div className="tv-wl-search">
              <Search size={14} className="tv-wl-search-icon" />
              <input
                type="text"
                placeholder="Find stock to add..."
                value={addQuery}
                onChange={(e) => setAddQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    const candidate = addSuggestions[0]?.symbol ?? addQuery.trim();
                    if (candidate) {
                      if (activeGroup) void handleAddStockToActiveGroup(activeGroup, candidate);
                      else void handleAddWatchlist(candidate);
                    }
                  } else if (e.key === "Escape") {
                    setAddQuery("");
                    setAddSuggestions([]);
                  }
                }}
              />
            </div>
            <button
              type="button"
              className="tv-wl-add-btn"
              disabled={!addQuery.trim() || addingBusy}
              onClick={() => {
                const candidate = addSuggestions[0]?.symbol ?? addQuery.trim();
                if (candidate) {
                  if (activeGroup) void handleAddStockToActiveGroup(activeGroup, candidate);
                  else void handleAddWatchlist(candidate);
                }
              }}
              title={activeGroup ? `Add stock to ${activeGroup.name}` : "Add stock to Watchlist"}
            >
              <Plus size={13} />
              <span>Add</span>
            </button>
          </div>

          {addQuery.trim() && addSuggestions.length > 0 && (
            <div className="tv-wl-suggestions">
              {addSuggestions.map((stk) => {
                const symUpper = stk.symbol.toUpperCase();
                const inTarget = activeGroup
                  ? activeGroup.symbols.some((s) => s.toUpperCase() === symUpper)
                  : savedSymbolSet.has(symUpper);
                return (
                  <button
                    key={stk.symbol}
                    type="button"
                    className="tv-wl-suggestion-item"
                    onClick={() => {
                      if (inTarget) {
                        selectStock(stk.symbol);
                        setAddQuery("");
                        setAddSuggestions([]);
                      } else if (activeGroup) {
                        void handleAddStockToActiveGroup(activeGroup, stk.symbol);
                      } else {
                        void handleAddWatchlist(stk.symbol);
                      }
                    }}
                  >
                    <span className="tv-wl-sugg-left">
                      <b>{stk.symbol}</b>
                      <small>{stk.name}</small>
                    </span>
                    <span className={`tv-wl-sugg-tag ${inTarget ? "saved" : "add"}`}>
                      {inTarget ? (activeGroup ? "In group" : "Saved") : "+ Add"}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {wlNotice && (
          <div className={`tv-wl-notice ${wlNotice.kind}`}>
            <span>{wlNotice.text}</span>
          </div>
        )}

        {/* Watchlist Groups Bar */}
        <div className="tv-wl-groups-row">
          <button
            type="button"
            className={`tv-wl-group-chip ${activeGroupId === null ? "active" : ""}`}
            onClick={() => { setActiveGroupId(null); setScreenerTabActive(false); }}
          >
            All Saved
          </button>
          <button
            type="button"
            className={`tv-wl-group-chip ${screenerTabActive ? "active" : ""}`}
            onClick={() => { setScreenerTabActive(true); setActiveGroupId(null); }}
            title="Screener results"
          >
            <Filter size={11} /> Screener ({screenerResult?.count ?? 0})
          </button>
          {watchlistGroups.map((grp) => (
            <div key={grp.id} className="tv-wl-group-pill-wrap">
              <button
                type="button"
                className={`tv-wl-group-chip ${activeGroupId === grp.id ? "active" : ""}`}
                onClick={() => setActiveGroupId(activeGroupId === grp.id ? null : grp.id)}
                title={`${grp.name} (${grp.symbols.length} stocks)`}
              >
                {grp.name} ({grp.symbols.length})
              </button>
              <button
                type="button"
                className="tv-wl-group-icon-btn"
                title={`Rename ${grp.name}`}
                aria-label={`Rename ${grp.name}`}
                onClick={() => {
                  setEditingGroupId(grp.id);
                  setEditingGroupName(grp.name);
                }}
              >
                <Pencil size={10} />
              </button>
              <button
                type="button"
                className="tv-wl-group-icon-btn danger"
                title={deleteGroupConfirm?.id === grp.id ? `Confirm delete ${grp.name}` : `Delete ${grp.name}`}
                aria-label={deleteGroupConfirm?.id === grp.id ? `Confirm delete ${grp.name}` : `Delete ${grp.name}`}
                onClick={() => {
                  if (deleteGroupConfirm?.id === grp.id) {
                    void handleDeleteGroup(grp);
                    setDeleteGroupConfirm(null);
                  } else {
                    setDeleteGroupConfirm({ id: grp.id, name: grp.name });
                  }
                }}
              >
                {deleteGroupConfirm?.id === grp.id ? <Trash2 size={11} color="#dc2626" /> : <X size={11} />}
              </button>
            </div>
          ))}
          <button
            type="button"
            className="tv-wl-group-chip tv-wl-group-add"
            onClick={() => setShowGroupCreate((v) => !v)}
            title="Create Watchlist Group"
          >
            <FolderPlus size={11} />
            <span>+ Group</span>
          </button>
        </div>

        {editingGroupId !== null && (
          <div className="tv-wl-group-create">
            <input
              type="text"
              placeholder="Rename group..."
              aria-label="Rename group"
              value={editingGroupName}
              onChange={(e) => setEditingGroupName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  const targetGrp = watchlistGroups.find((g) => g.id === editingGroupId);
                  if (targetGrp) void handleRenameGroup(targetGrp, editingGroupName);
                } else if (e.key === "Escape") {
                  setEditingGroupId(null);
                  setEditingGroupName("");
                }
              }}
            />
            <button
              type="button"
              onClick={() => {
                const targetGrp = watchlistGroups.find((g) => g.id === editingGroupId);
                if (targetGrp) void handleRenameGroup(targetGrp, editingGroupName);
              }}
            >
              <Check size={12} />
            </button>
            <button
              type="button"
              className="tv-wl-group-cancel-btn"
              aria-label="Cancel rename"
              onClick={() => {
                setEditingGroupId(null);
                setEditingGroupName("");
              }}
            >
              <X size={12} />
            </button>
          </div>
        )}

        {showGroupCreate && (
          <div className="tv-wl-group-create">
            <input
              type="text"
              placeholder="New group name..."
              value={newGroupName}
              onChange={(e) => setNewGroupName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  void handleCreateGroup();
                }
              }}
            />
            <button type="button" onClick={() => void handleCreateGroup()}>
              Create
            </button>
          </div>
        )}

        {/* Watchlist Filters: All tab + Any Sector dropdown + Favourites */}
        <div className="tv-wl-filter-row" ref={sectorPickerRef}>
          <button
            type="button"
            className={`tv-wl-filter-btn ${selectedSector === "Any Sector" && !showFavoritesOnly ? "active" : ""}`}
            onClick={() => {
              handleSelectSector("Any Sector");
              setShowFavoritesOnly(false);
              setSectorMenuOpen(false);
            }}
          >
            All
          </button>

          <div className="tv-wl-sector-picker">
            <button
              type="button"
              className={`tv-wl-filter-btn tv-wl-sector-trigger ${
                selectedSector !== "Any Sector" || sectorMenuOpen ? "active" : ""
              }`}
              onClick={() => setSectorMenuOpen((prev) => !prev)}
              aria-haspopup="listbox"
              aria-expanded={sectorMenuOpen}
            >
              <span className="tv-wl-sector-trigger-label">{selectedSector}</span>
              <span className="tv-wl-sector-trigger-right">
                {favoriteSectors.length > 0 && (
                  <span
                    className="tv-wl-sector-fav-count"
                    title={`${favoriteSectors.length} favorite sector(s)`}
                  >
                    <Star size={10} fill="#eab308" color="#eab308" />
                    {favoriteSectors.length}
                  </span>
                )}
                <ChevronDown size={12} />
              </span>
            </button>

            {sectorMenuOpen && (
              <div className="tv-wl-sector-menu" role="listbox" aria-label="Filter by sector">
                {orderedSectorOptions.map((sec) => {
                  const cnt = sectorSavedCounts[sec] ?? 0;
                  const isAll = sec === "Any Sector";
                  const isFav = !isAll && favoriteSectorSet.has(sec);
                  return (
                    <div
                      key={sec}
                      role="option"
                      tabIndex={0}
                      aria-selected={selectedSector === sec}
                      className={`tv-wl-sector-option ${selectedSector === sec ? "active" : ""}`}
                      onClick={() => {
                        handleSelectSector(sec);
                        setSectorMenuOpen(false);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          handleSelectSector(sec);
                          setSectorMenuOpen(false);
                        }
                      }}
                    >
                      <span className="tv-wl-sector-left">
                        {!isAll && (
                          <button
                            type="button"
                            className={`tv-wl-star-btn ${isFav ? "is-fav" : ""}`}
                            onClick={(e) => {
                              e.preventDefault();
                              e.stopPropagation();
                              handleToggleFavoriteSector(sec);
                            }}
                            onMouseDown={(e) => e.stopPropagation()}
                            title={
                              isFav
                                ? `Remove ${sec} from favorite sectors`
                                : `Mark ${sec} as favorite sector`
                            }
                            aria-label={
                              isFav
                                ? `Remove ${sec} from favorite sectors`
                                : `Mark ${sec} as favorite sector`
                            }
                          >
                            <Star size={11} fill={isFav ? "#eab308" : "none"} />
                          </button>
                        )}
                        <span className="tv-wl-sector-name">{sec}</span>
                      </span>
                      <small>{cnt}</small>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <button
            type="button"
            className={`tv-wl-filter-btn tv-wl-fav-pill ${showFavoritesOnly ? "active" : ""}`}
            onClick={() => setShowFavoritesOnly((prev) => !prev)}
            title="Favourite stocks: starred in this sector / total starred"
          >
            <Star size={12} fill={showFavoritesOnly || favoritesCount > 0 ? "#eab308" : "none"} color="#eab308" />
            <span>{favoritesCount}</span>
          </button>
        </div>

        <div className="tv-wl-col-head">
          <span>Symbol</span>
          <span>Last</span>
          <span>Chg %</span>
          <span />
        </div>

        <div className={`tv-wl-rows ${listRefreshError ? "is-stale" : ""}`}>
          {/* Pinned Benchmark Index Row shown in All Saved view */}
           {activeGroup === null && !screenerTabActive && (
          <div
            role="button"
            tabIndex={0}
            className={`tv-wl-row tv-wl-pinned-index ${isKse100Symbol(selectedSymbol) ? "active" : ""}`}
            onMouseEnter={() => api.prefetchStock(DEFAULT_CHART_SYMBOL, "1D")}
            onClick={() => selectStock(DEFAULT_CHART_SYMBOL)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                selectStock(DEFAULT_CHART_SYMBOL);
              }
            }}
            title={`${DEFAULT_CHART_NAME} · Click to view KSE-100 Index chart`}
          >
            <span className="tv-wl-sym-cell">
              <span className="tv-wl-index-badge">IDX</span>
              <span className="tv-wl-sym">KSE-100</span>
            </span>
            <span className="tv-wl-last">
              {kse100Quote && kse100Quote.price > 0 ? formatNumber(kse100Quote.price) : "—"}
            </span>
            <span
              className={`tv-wl-chg ${
                !kse100Quote ? "" : (kse100Quote.change_pct ?? 0) >= 0 ? "tv-up" : "tv-down"
              }`}
            >
              {!kse100Quote
                ? "—"
                : `${kse100Quote.change_pct >= 0 ? "+" : ""}${kse100Quote.change_pct.toFixed(2)}%`}
            </span>
            <span />
          </div>
          )}

          {loadingWatchlist && watchlistStocks.length === 0 ? (
            <div className="tv-wl-empty">Loading saved watchlist…</div>
          ) : (
            filteredWatchlist.map((stk) => {
              const active = stk.symbol === selectedSymbol;
              const pos = stk.change_pct >= 0;
              const isFav = Boolean(stk.is_favorite);
              return (
                <div
                  key={stk.symbol}
                  role="button"
                  tabIndex={0}
                  className={`tv-wl-row ${active ? "active" : ""}`}
                  onMouseEnter={() => api.prefetchStock(stk.symbol, timeframe)}
                  onTouchStart={() => api.prefetchStock(stk.symbol, timeframe)}
                  onClick={() => selectStock(stk.symbol)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      selectStock(stk.symbol);
                    }
                  }}
                  title={`${stk.name} (${stk.sector})${
                    priceChangeTimes[stk.symbol.toUpperCase()]
                      ? ` · Last price change: ${priceChangeTimes[stk.symbol.toUpperCase()]} PKT`
                      : stk.updated_at
                      ? ` · Source: ${stk.updated_at}`
                      : ""
                  }`}
                >
                  <span className="tv-wl-sym-cell">
                    <button
                      type="button"
                      className={`tv-wl-star-btn ${isFav ? "is-fav" : ""}`}
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleToggleFavorite(stk.symbol, isFav);
                      }}
                      title={isFav ? `Remove ${stk.symbol} from Favourites` : `Add ${stk.symbol} to Favourites`}
                      aria-label={isFav ? `Remove ${stk.symbol} from Favourites` : `Add ${stk.symbol} to Favourites`}
                    >
                      <Star size={11} fill={isFav ? "#eab308" : "none"} />
                    </button>
                    <span className="tv-wl-sym">{stk.symbol}</span>
                  </span>
                  <span className="tv-wl-last">
                    {hasNoQuoteData(stk) ? "No data" : formatNumber(stk.price)}
                  </span>
                  <span className={`tv-wl-chg ${hasNoQuoteData(stk) ? "" : pos ? "tv-up" : "tv-down"}`}>
                    {hasNoQuoteData(stk) ? "—" : `${pos ? "+" : ""}${stk.change_pct.toFixed(2)}%`}
                  </span>
                  <span className="tv-wl-row-actions" onClick={(e) => e.stopPropagation()}>
                    <GroupMembershipMenu
                      symbol={stk.symbol}
                      groups={watchlistGroups}
                      activeGroup={activeGroup}
                      onToggleGroupStock={handleToggleStockInGroup}
                      onCreateGroupWithStock={handleCreateGroupWithStock}
                      compact
                    />
                    {activeGroup ? (
                      <button
                        type="button"
                        className="tv-wl-remove-btn"
                        title={`Remove from this group`}
                        aria-label={`Remove ${stk.symbol} from this group`}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleToggleStockInGroup(activeGroup, stk.symbol);
                        }}
                      >
                        <X size={11} />
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="tv-wl-remove-btn"
                        title={`Remove ${stk.symbol} from watchlist`}
                        aria-label={`Remove ${stk.symbol} from watchlist`}
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleRemoveWatchlist(stk.symbol);
                        }}
                      >
                        <Trash2 size={11} />
                      </button>
                    )}
                  </span>
                </div>
              );
            })
          )}
            {screenerTabActive && screenerResult && (
              <div className="tv-wl-empty" style={{ opacity: 0.85 }}>
                <div>{screenerResult.summary} · {screenerResult.count} stocks</div>
                <div style={{ marginTop: 6 }}>
                  <button type="button" onClick={() => void handleSaveScreenerAsGroup()} style={{ background: "none", border: "1px solid #e5e7eb", borderRadius: 4, padding: "4px 10px", cursor: "pointer", fontSize: 12 }}>
                    Save as group
                  </button>
                </div>
              </div>
            )}
           {!loadingWatchlist && filteredWatchlist.length === 0 && (
             <div className="tv-wl-empty">
               {activeGroup && activeGroup.symbols.length === 0
                 ? "No stocks in this group yet — add one"
                 : screenerTabActive && !screenerResult
                 ? "No screener result yet — apply a filter on the Screener page."
                 : activeGroup && selectedSector !== "Any Sector"
                 ? (
                     <>
                       {activeGroup.symbols.length} stocks hidden by filter: {selectedSector} —{" "}
                       <button type="button" onClick={() => setSelectedSector("Any Sector")} style={{ background: "none", border: "none", color: "#2962ff", cursor: "pointer", padding: 0 }}>
                         Clear filter
                       </button>
                     </>
                   )
                 : activeGroup
                 ? `No stocks match filters inside ${activeGroup.name}.`
                 : watchlistStocks.length === 0
                 ? "Your watchlist is empty. Search above to add PSX stocks."
                 : showFavoritesOnly
                 ? `No Favourite stocks${selectedSector !== "Any Sector" ? ` in ${selectedSector}` : ""}. Click the star beside a stock.`
                 : `No saved ${selectedSector} stocks in your watchlist.`}
             </div>
           )}
        </div>

        <div className="tv-wl-footer-hint">
          Synced with My Watchlist · Add or remove stocks in either place.
        </div>
      </aside>
      )}

      {rightPanel && rightPanel !== "watchlist" && !focusMode && (
        <aside className="tv-chart-side-panel" aria-label={rightPanel}>
          <div className="tv-side-panel-header">
            <b>{{
              sectors: "Sectors and stocks",
              alerts: "Alerts",
              notifications: "Notifications",
              info: "Stock info",
              notes: "Notes",
            }[rightPanel]}</b>
            <button type="button" className="tv-side-close" title="Close panel" onClick={() => {
              setRightPanel(null);
              persistPanelState(null, false);
            }}><X size={14} /></button>
          </div>
          {rightPanel === "sectors" && (
            <div className="tv-side-panel-content">
              <select value={selectedSector} onChange={(e) => handleSelectSector(e.target.value)}>
                {orderedSectorOptions.map((sector) => <option key={sector} value={sector}>{sector}</option>)}
              </select>
                <input type="search" value={sectorStockQuery} onChange={(e) => setSectorStockQuery(e.target.value)} placeholder="Search stock" />
                <button type="button" onClick={() => setSectorsPanelScreener((v) => !v)} style={{ width: "100%", padding: "4px 8px", fontSize: 12, cursor: "pointer", border: "1px solid var(--border,#24304a)", background: sectorsPanelScreener ? "var(--accent,#2962ff)" : "var(--card,#131a2b)", color: sectorsPanelScreener ? "#fff" : "var(--text,#e6e8ef)", borderRadius: 4, marginTop: 4 }}>
                  Screener ({screenerResult?.count ?? 0})
                </button>
               <div style={{ position: "sticky", top: 0, display: "flex", alignItems: "center", gap: 8, padding: "4px 6px", fontSize: 10, color: "var(--muted, #9aa3b2)", background: "var(--card, #131a2b)", borderBottom: "1px solid var(--border, #24304a)", zIndex: 2 }}>
                 <span style={{ width: 14 }} />
                 <span style={{ flex: 1 }}>Symbol</span>
                 <span style={{ width: 52, textAlign: "right" }}>Last</span>
                 <span style={{ width: 52, textAlign: "right" }}>Chg</span>
                 <span style={{ width: 52, textAlign: "right" }}>Chg%</span>
               </div>
                <div className="tv-sector-stock-list">
                   {(sectorsPanelScreener && screenerResult?.symbols?.length
                     ? screenerResult.symbols.map((sym) => {
                         const upper = sym.toUpperCase();
                         const found = catalogStocks.find((s) => s.symbol.toUpperCase() === upper) || sectorStockRows.find((s) => s.symbol.toUpperCase() === upper);
                         return found ?? { symbol: upper, name: upper, sector: "Unknown", price: 0, change_pct: 0, volume: null, market_cap: null, dividend_yield: null, is_favorite: favoriteStockSymbols.has(upper), data_source: "PSX_LENS" } as Stock;
                       })
                     : [...sectorStockRows].sort((a, b) => {
                         const aFav = favoriteStockSymbols.has(a.symbol.toUpperCase()) ? 0 : 1;
                         const bFav = favoriteStockSymbols.has(b.symbol.toUpperCase()) ? 0 : 1;
                         return aFav - bFav;
                       })
                   ).map((stock) => (
                    <button type="button" key={stock.symbol} className={stock.symbol === selectedSymbol ? "active" : ""} onClick={() => selectStock(stock.symbol)}>
                      <Star
                        size={11}
                        fill={favoriteStockSymbols.has(stock.symbol.toUpperCase()) ? "#eab308" : "none"}
                        onClick={(event) => {
                          event.stopPropagation();
                          const symbol = stock.symbol.toUpperCase();
                          const isFavorite = favoriteStockSymbols.has(symbol);
                          void saveWithRetry(
                            `sector panel stock star ${symbol}`,
                            () => api.toggleFavoriteStock(symbol, !isFavorite),
                            {
                              onSaved: (res) => {
                                setFavoriteStockSymbols(new Set(res.favorite_stocks.map((s) => s.toUpperCase())));
                              },
                            },
                          ).catch(() => {});
                        }}
                      />
                      <b>{stock.symbol}</b>
                      <span style={{ marginLeft: "auto", display: "flex", gap: 8, fontSize: 11 }}>
                        <span>{formatNumber(stock.price)}</span>
                        {(() => {
                          const pct = stock.change_pct ?? 0;
                          const chg = stock.price - stock.price / (1 + pct / 100);
                          const color = pct > 0 ? "#16a34a" : pct < 0 ? "#dc2626" : "#6b7280";
                          return (
                            <>
                              <span style={{ color }}>{Number.isFinite(chg) ? chg.toFixed(2) : "–"}</span>
                              <span style={{ color }}>{pct >= 0 ? "+" : ""}{pct.toFixed(2)}%</span>
                            </>
                          );
                        })()}
                      </span>
                    </button>
                  ))}
              </div>
            </div>
          )}
          {rightPanel === "alerts" && (
            <div className="tv-side-panel-content">
              <div className="tv-alert-create">
                <select value={alertCondition} onChange={(e) => setAlertCondition(e.target.value as "above" | "below")}>
                  <option value="above">Above</option>
                  <option value="below">Below</option>
                </select>
                <input type="number" min="0.01" step="0.01" placeholder="Target price" value={alertTarget} onChange={(e) => setAlertTarget(e.target.value)} />
                <button type="button" onClick={async () => {
                  const target = Number(alertTarget);
                  if (!Number.isFinite(target) || target <= 0) return;
                  await api.createAlert({ symbol: selectedSymbol, condition: alertCondition, target_price: target });
                  setAlertTarget("");
                  const res = await api.alerts();
                  setAlerts(res.items ?? []);
                }}>Add alert</button>
              </div>
              {alerts.filter((a) => a.symbol === selectedSymbol).map((a) => (
                <div className="tv-alert-row" key={a.id}>
                  <button type="button" className={a.is_active ? "active" : ""} onClick={async () => {
                    await api.updateAlert(a.id, { is_active: !a.is_active });
                    const res = await api.alerts(); setAlerts(res.items ?? []);
                  }}>{a.condition === "above" ? "Above" : "Below"} {formatNumber(a.target_price)}</button>
                  <button type="button" title="Delete alert" onClick={async () => {
                    await api.deleteAlert(a.id); const res = await api.alerts(); setAlerts(res.items ?? []);
                  }}><Trash2 size={12} /></button>
                </div>
              ))}
            </div>
          )}
          {rightPanel === "notifications" && (
            <div className="tv-side-panel-content">
              {alerts.filter((a) => a.is_active).map((a) => {
                const price = notificationPrices[a.symbol.toUpperCase()];
                if (!Number.isFinite(price)) return null;
                const triggered = a.condition === "above" ? price >= a.target_price : price <= a.target_price;
                return triggered ? <div className="tv-alert-row" key={a.id}><b>{a.symbol}</b> triggered {a.condition} {formatNumber(a.target_price)}</div> : null;
              })}
              {alerts.filter((a) => a.is_active).every((a) => {
                const price = notificationPrices[a.symbol.toUpperCase()];
                if (!Number.isFinite(price)) return true;
                return a.condition === "above" ? price < a.target_price : price > a.target_price;
              }) && <div className="tv-side-empty">No triggered alerts.</div>}
            </div>
          )}
          {rightPanel === "info" && (
            <div className="tv-stock-info">
              {[
                ["Open", selectedDetail?.open == null ? "N/A" : formatNumber(selectedDetail.open)],
                ["Day range", selectedDetail?.low == null || selectedDetail?.high == null ? "N/A" : `${formatNumber(selectedDetail.low)} – ${formatNumber(selectedDetail.high)}`],
                ["Volume", selectedDetail?.volume == null ? "N/A" : formatNumber(selectedDetail.volume)],
                ["52-week range", selectedDetail?.low_52w == null || selectedDetail?.high_52w == null ? "N/A" : `${formatNumber(selectedDetail.low_52w)} – ${formatNumber(selectedDetail.high_52w)}`],
                ["P/E", selectedDetail?.pe_ratio == null ? "N/A" : `${formatNumber(selectedDetail.pe_ratio)}x`],
                ["EPS", "N/A"],
                ["Dividend yield", selectedDetail?.dividend_yield == null ? "N/A" : `${formatNumber(selectedDetail.dividend_yield)}%`],
                ["Market cap", selectedDetail?.market_cap == null ? "N/A" : `PKR ${formatNumber(selectedDetail.market_cap)}`],
              ].map(([label, value]) => <div key={label}><span>{label}</span><b>{value}</b></div>)}
            </div>
          )}
          {rightPanel === "notes" && (
            <div className="tv-side-panel-content">
              <textarea className="tv-stock-note" value={stockNote} onChange={(e) => setStockNote(e.target.value)} placeholder={`Notes for ${selectedSymbol}`} />
              <button type="button" className="tv-side-save" disabled={savingNote} onClick={async () => {
                setSavingNote(true);
                await api.saveStockNote(selectedSymbol, stockNote).finally(() => setSavingNote(false));
              }}>{savingNote ? "Saving…" : "Save note"}</button>
            </div>
          )}
        </aside>
      )}

      {/* Indicators Dropdown / Manager Modal (4 Supported Indicators Only) */}
      <IndicatorsMenu
        open={showIndicatorsMenu}
        state={indicators}
        onClose={() => setShowIndicatorsMenu(false)}
        onAddMa={handleAddMa}
        onToggleIndicator={handleToggleIndicator}
        onRemoveMa={handleRemoveMa}
        onOpenSettings={setSettingsTarget}
      />

      {/* TradingView-style Chart & Indicator Settings Modal */}
      <IndicatorSettingsModal
        target={settingsTarget}
        state={indicators}
        logScale={logScale}
        rsiHeightRatio={rsiHeightRatio}
        onSelectTarget={setSettingsTarget}
        onUpdateState={handleUpdateIndicators}
        onToggleLogScale={handleToggleLogScale}
        onResetLayout={handleResetLayout}
        onRemoveMa={handleRemoveMa}
        onClose={() => setSettingsTarget(null)}
      />
    </div>
  );
}

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}
