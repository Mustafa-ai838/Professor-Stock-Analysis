import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Bookmark,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Download,
  Filter,
  Info,
  RefreshCw,
  RotateCcw,
  Search,
  Star,
  X,
} from "lucide-react";
import {
  ErrorState,
  LoadingState,
  formatDataUnavailableLabel,
  formatMarketClosedLabel,
  formatNumber,
} from "../components/ui";
import { formatTimeHHMM, hasNoQuoteData, useMarketSchedule, usePolling } from "../hooks/usePolling";
import { SETTINGS_VERSION } from "../config/chartConfig";
import { GICS_SECTOR_GROUPS } from "../config/sectorMapping";
import { formatSaveErrorReason, saveWithRetry } from "../services/persistence";
import { downloadCsv } from "../services/csv";
import { api, ApiError } from "../services/api";
import type { BatchQuoteItem, ScreenerResponse } from "../types";

type TimeframeOption = "daily" | "weekly" | "monthly";
type RsiOperator = "over" | "under" | "between";
type RsiBoxField = "rsiDaily" | "rsiWeekly" | "rsiMonthly";
type RsiBoxState = {
  active: boolean;
  op: RsiOperator;
  min: string;
  max: string;
};

type ScreenerFilters = {
  timeframe: TimeframeOption;
  rsiDaily: RsiBoxState;
  rsiWeekly: RsiBoxState;
  rsiMonthly: RsiBoxState;
  sector: string;
  dividend: string;
  minPrice: string;
  maxPrice: string;
  volume: string;
  percentChange: string;
  symbol: string;
};

type SortKey = "symbol" | "price" | "change_pct" | "volume" | "rsi" | "rsi_daily" | "rsi_weekly" | "rsi_monthly";

const DEFAULT_RSI_BOX: RsiBoxState = { active: false, op: "over", min: "60", max: "70" };

const DEFAULT_FILTERS: ScreenerFilters = {
  timeframe: "daily",
  rsiDaily: { active: true, op: "over", min: "60", max: "70" },
  rsiWeekly: { ...DEFAULT_RSI_BOX },
  rsiMonthly: { ...DEFAULT_RSI_BOX },
  sector: "All Sectors",
  dividend: "Any",
  minPrice: "",
  maxPrice: "",
  volume: "Any",
  percentChange: "Any",
  symbol: "",
};

const RSI_BOX_DEFS: Array<{ field: RsiBoxField; id: "daily" | "weekly" | "monthly"; label: string }> = [
  { field: "rsiDaily", id: "daily", label: "Daily RSI" },
  { field: "rsiWeekly", id: "weekly", label: "Weekly RSI" },
  { field: "rsiMonthly", id: "monthly", label: "Monthly RSI" },
];

const RSI_PRESETS: Array<{ label: string; op: "over" | "under"; val: string }> = [
  { label: "Over 90", op: "over", val: "90" },
  { label: "Over 80", op: "over", val: "80" },
  { label: "Over 70", op: "over", val: "70" },
  { label: "Over 60", op: "over", val: "60" },
  { label: "Under 40", op: "under", val: "40" },
  { label: "Under 30", op: "under", val: "30" },
  { label: "Under 20", op: "under", val: "20" },
  { label: "Under 10", op: "under", val: "10" },
];

function parseRsiNum(raw: string): number | null {
  if (!raw.trim()) return null;
  const num = Number(raw);
  if (!Number.isFinite(num)) return null;
  return Math.max(0, Math.min(100, num));
}

function normalizeRsiBox(raw: unknown, fallback: RsiBoxState): RsiBoxState {
  if (!raw || typeof raw !== "object") return { ...fallback };
  const obj = raw as Record<string, unknown>;
  const op: RsiOperator = obj.op === "under" || obj.op === "between" ? obj.op : "over";
  return {
    active: Boolean(obj.active),
    op,
    min: typeof obj.min === "string" ? obj.min : fallback.min,
    max: typeof obj.max === "string" ? obj.max : fallback.max,
  };
}

function formatRsiTriggerText(box: RsiBoxState): string {
  if (!box.active) return "Any";
  if (box.op === "under") return `Under ${box.min || "40"}`;
  if (box.op === "between") return `Between ${box.min || "40"} - ${box.max || "60"}`;
  return `Over ${box.min || "60"}`;
}

function formatRsiReadback(label: string, box: RsiBoxState): string {
  if (box.op === "under") return `${label} is under ${box.min || "40"}`;
  if (box.op === "between") return `${label} is between ${box.min || "40"} and ${box.max || "60"}`;
  return `${label} is over ${box.min || "60"}`;
}

const TIMEFRAME_META: Record<
  TimeframeOption,
  { label: string; priceLabel: string; shortNote: string; description: string }
> = {
  monthly: {
    label: "Monthly",
    priceLabel: "Monthly Price",
    shortNote: "1M Avg Price · 1M Chg · Monthly RSI",
    description: "21-session Monthly Price, 1M Return, 1M Volume & 14M RSI",
  },
  weekly: {
    label: "Weekly",
    priceLabel: "Weekly Price",
    shortNote: "1W Avg Price · 1W Chg · Weekly RSI",
    description: "5-session Weekly Price, 1W Return, 1W Volume & 14W RSI",
  },
  daily: {
    label: "Daily",
    priceLabel: "Daily Price",
    shortNote: "Daily Close · 1D Chg · Daily RSI",
    description: "Latest Daily Close, 1D Return, Daily Volume & 14D RSI",
  },
};

const TIMEFRAME_CHOICES: TimeframeOption[] = ["monthly", "weekly", "daily"];

const FALLBACK_SECTORS = [
  "Automobile Assembler",
  "Automobile Parts & Accessories",
  "Cable & Electrical Goods",
  "Cement",
  "Chemical",
  "Commercial Banks",
  "Engineering",
  "Fertilizer",
  "Food & Personal Care Products",
  "Glass & Ceramics",
  "Insurance",
  "Inv. Banks / Inv. Cos. / Securities Cos.",
  "Leather & Tanneries",
  "Miscellaneous",
  "Oil & Gas Exploration Companies",
  "Oil & Gas Marketing Companies",
  "Paper, Board & Packaging",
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
];

function formatVolumeShort(vol: number | null | undefined): string {
  if (vol === null || vol === undefined) return "—";
  if (vol >= 1_000_000) return `${(vol / 1_000_000).toFixed(1)}M`;
  if (vol >= 1_000) return `${(vol / 1_000).toFixed(1)}K`;
  return String(vol);
}

function formatShortDate(value: string | null | undefined): string | null {
  if (!value) return null;
  const iso = value.slice(0, 10);
  const parsed = new Date(`${iso}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(parsed);
}

const SCREENER_STRATEGY_STORAGE_PREFIX = "psa_screener_strategy_v1:";
const LEGACY_SCREENER_STRATEGY_KEY = "psa_screener_strategy_v1";

function screenerStrategyStorageKey(): string {
  const email = localStorage.getItem("psa_email")?.trim().toLowerCase() || "guest";
  return `${SCREENER_STRATEGY_STORAGE_PREFIX}${email}`;
}

const VALID_SORT_KEYS: SortKey[] = [
  "symbol",
  "price",
  "change_pct",
  "volume",
  "rsi",
  "rsi_daily",
  "rsi_weekly",
  "rsi_monthly",
];

interface StoredScreenerStrategy {
  filters: ScreenerFilters;
  sortBy: SortKey;
  order: "asc" | "desc";
  pageSize?: number;
  updatedAt: number;
}

interface NamedScreenerStrategy {
  id: string;
  name: string;
  filters: ScreenerFilters;
  sortBy: SortKey;
  order: "asc" | "desc";
  updatedAt: number;
}

function normalizeSavedStrategies(raw: unknown): NamedScreenerStrategy[] {
  if (!Array.isArray(raw)) return [];
  const out: NamedScreenerStrategy[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    const name = typeof rec.name === "string" ? rec.name.trim() : "";
    const parsed = parseSavedStrategy(rec.filters && typeof rec.filters === "object" ? { ...rec.filters, sortBy: rec.sortBy, order: rec.order } : rec);
    if (!name || !parsed) continue;
    out.push({
      id: typeof rec.id === "string" && rec.id ? rec.id : `${Date.now()}-${out.length}`,
      name,
      filters: parsed.filters,
      sortBy: parsed.sortBy,
      order: parsed.order,
      updatedAt: typeof rec.updatedAt === "number" ? rec.updatedAt : Date.now(),
    });
  }
  return out;
}

function parseSavedStrategy(rawObj: unknown): StoredScreenerStrategy | null {
  if (!rawObj || typeof rawObj !== "object") return null;
  const s = rawObj as Record<string, unknown>;
  const hasStrategyFields =
    typeof s.timeframe === "string" ||
    Boolean(s.rsiDaily) ||
    Boolean(s.rsiWeekly) ||
    Boolean(s.rsiMonthly) ||
    typeof s.dailyRsi === "string" ||
    typeof s.minRsi === "string";
  if (!hasStrategyFields) return null;

  const validTf: TimeframeOption =
    s.timeframe === "weekly" || s.timeframe === "monthly" || s.timeframe === "daily"
      ? s.timeframe
      : DEFAULT_FILTERS.timeframe;

  const boxFromThreshold = (val: unknown): RsiBoxState => {
    const str = typeof val === "string" ? val.trim() : typeof val === "number" ? String(val) : "";
    return str ? { active: true, op: "over", min: str, max: "70" } : { ...DEFAULT_RSI_BOX };
  };

  const legacyDaily =
    typeof s.minRsi === "string"
      ? boxFromThreshold(s.minRsi)
      : typeof s.dailyRsi === "string"
      ? boxFromThreshold(s.dailyRsi)
      : { ...DEFAULT_RSI_BOX };

  const filters: ScreenerFilters = {
    timeframe: validTf,
    rsiDaily: s.rsiDaily ? normalizeRsiBox(s.rsiDaily, DEFAULT_FILTERS.rsiDaily) : legacyDaily,
    rsiWeekly: s.rsiWeekly
      ? normalizeRsiBox(s.rsiWeekly, DEFAULT_FILTERS.rsiWeekly)
      : typeof s.weeklyRsi === "string"
      ? boxFromThreshold(s.weeklyRsi)
      : { ...DEFAULT_RSI_BOX },
    rsiMonthly: s.rsiMonthly
      ? normalizeRsiBox(s.rsiMonthly, DEFAULT_FILTERS.rsiMonthly)
      : typeof s.monthlyRsi === "string"
      ? boxFromThreshold(s.monthlyRsi)
      : { ...DEFAULT_RSI_BOX },
    sector: typeof s.sector === "string" ? s.sector : DEFAULT_FILTERS.sector,
    dividend: typeof s.dividend === "string" ? s.dividend : DEFAULT_FILTERS.dividend,
    minPrice: typeof s.minPrice === "string" ? s.minPrice : "",
    maxPrice: typeof s.maxPrice === "string" ? s.maxPrice : "",
    volume: typeof s.volume === "string" ? s.volume : DEFAULT_FILTERS.volume,
    percentChange: typeof s.percentChange === "string" ? s.percentChange : DEFAULT_FILTERS.percentChange,
    symbol: typeof s.symbol === "string" ? s.symbol : "",
  };
  const sortBy: SortKey =
    typeof s.sortBy === "string" && VALID_SORT_KEYS.includes(s.sortBy as SortKey)
      ? (s.sortBy as SortKey)
      : "change_pct";
  const order: "asc" | "desc" = s.order === "asc" || s.order === "desc" ? s.order : "desc";
  const updatedAt = typeof s.updatedAt === "number" && Number.isFinite(s.updatedAt) ? s.updatedAt : 0;
  return { filters, sortBy, order, updatedAt };
}

function loadCachedScreenerStrategy(): StoredScreenerStrategy | null {
  try {
    const raw =
      localStorage.getItem(screenerStrategyStorageKey()) ??
      localStorage.getItem(LEGACY_SCREENER_STRATEGY_KEY);
    if (raw) {
      return parseSavedStrategy(JSON.parse(raw));
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

function saveCachedScreenerStrategy(payload: ScreenerFilters & { sortBy: SortKey; order: "asc" | "desc"; updatedAt: number }) {
  try {
    const serialized = JSON.stringify(payload);
    localStorage.setItem(screenerStrategyStorageKey(), serialized);
    localStorage.setItem(LEGACY_SCREENER_STRATEGY_KEY, serialized);
  } catch {
    // ignore storage errors
  }
}

export function Screener() {
  const initialSaved = useMemo(() => loadCachedScreenerStrategy(), []);
  const [filters, setFilters] = useState<ScreenerFilters>(() => initialSaved?.filters ?? DEFAULT_FILTERS);
  const [applied, setApplied] = useState<ScreenerFilters>(() => initialSaved?.filters ?? DEFAULT_FILTERS);
  const [sortBy, setSortBy] = useState<SortKey>(() => initialSaved?.sortBy ?? "change_pct");
  const [order, setOrder] = useState<"asc" | "desc">(() => initialSaved?.order ?? "desc");
  const [currentPage, setCurrentPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [exportingCsv, setExportingCsv] = useState(false);

  const [tfMenuOpen, setTfMenuOpen] = useState(false);
  const tfMenuRef = useRef<HTMLDivElement>(null);
  const [openRsiBox, setOpenRsiBox] = useState<RsiBoxField | null>(null);
  const rsiGridRef = useRef<HTMLDivElement>(null);
  const rsiApplyTimerRef = useRef<number | null>(null);

  const schedule = useMarketSchedule();
  const [data, setData] = useState<ScreenerResponse | null>(null);
  const [error, setError] = useState("");
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [lastQuotesUpdated, setLastQuotesUpdated] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [statusMessage, setStatusMessage] = useState("");
  const [savedStrategies, setSavedStrategies] = useState<NamedScreenerStrategy[]>([]);
  const [strategyName, setStrategyName] = useState("");
  const [favoriteStocks, setFavoriteStocks] = useState<Set<string>>(new Set());
  const [favoriteSectors, setFavoriteSectors] = useState<string[]>([]);
  const hydratedFromDbRef = useRef(false);
  const autoSaveTimerRef = useRef<number | null>(null);

  const dataRef = useRef<ScreenerResponse | null>(null);
  dataRef.current = data;
  const visibleSymbolsRef = useRef<string[]>([]);

  const navigate = useNavigate();

  // Close timeframe / RSI dropdowns on outside click or Escape
  useEffect(() => {
    if (!tfMenuOpen && !openRsiBox) return;
    const handleMouseDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (tfMenuOpen && tfMenuRef.current && !tfMenuRef.current.contains(target)) {
        setTfMenuOpen(false);
      }
      if (openRsiBox && rsiGridRef.current && !rsiGridRef.current.contains(target)) {
        setOpenRsiBox(null);
      }
    };
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setTfMenuOpen(false);
        setOpenRsiBox(null);
      }
    };
    window.addEventListener("mousedown", handleMouseDown);
    window.addEventListener("keydown", handleKey);
    return () => {
      window.removeEventListener("mousedown", handleMouseDown);
      window.removeEventListener("keydown", handleKey);
    };
  }, [tfMenuOpen, openRsiBox]);

  useEffect(() => {
    return () => {
      if (rsiApplyTimerRef.current !== null) window.clearTimeout(rsiApplyTimerRef.current);
    };
  }, []);

  // Authoritative DB load on mount (localStorage used strictly as instant pre-render cache)
  useEffect(() => {
    let active = true;
    Promise.all([
      api.screenerSettings(),
      api.favorites().catch(() => ({ favorite_sectors: [] as string[], favorite_stocks: [] as string[] })),
    ])
      .then(([res, favs]) => {
        if (!active) return;
        setFavoriteSectors(favs.favorite_sectors ?? []);
        setFavoriteStocks(new Set((favs.favorite_stocks ?? []).map((s) => s.toUpperCase())));

        const rawSettings = (res.settings || {}) as Record<string, unknown>;
        const serverStrategies = normalizeSavedStrategies(rawSettings.savedStrategies);
        setSavedStrategies(serverStrategies);

        const lastTarget =
          rawSettings.lastFilters && typeof rawSettings.lastFilters === "object"
            ? { ...(rawSettings.lastFilters as Record<string, unknown>), sortBy: rawSettings.sortBy, order: rawSettings.order, updatedAt: rawSettings.updatedAt }
            : rawSettings;
        const serverSaved = parseSavedStrategy(lastTarget);
        if (serverSaved) {
          setFilters(serverSaved.filters);
          setApplied(serverSaved.filters);
          setSortBy(serverSaved.sortBy);
          setOrder(serverSaved.order);
          if (typeof rawSettings.pageSize === "number" && [25, 50, 100].includes(rawSettings.pageSize)) {
            setPageSize(rawSettings.pageSize);
          }
          saveCachedScreenerStrategy({
            ...serverSaved.filters,
            sortBy: serverSaved.sortBy,
            order: serverSaved.order,
            updatedAt: serverSaved.updatedAt || Date.now(),
          });
        }
        hydratedFromDbRef.current = true;
      })
      .catch(() => {
        hydratedFromDbRef.current = true;
      });
    return () => {
      active = false;
    };
  }, []);

  // Auto-save last used screener filters/sort immediately on change (debounced briefly; DB first)
  useEffect(() => {
    if (!hydratedFromDbRef.current) return;
    const ts = Date.now();
    const payload = {
      ...applied,
      lastFilters: applied,
      sortBy,
      order,
      pageSize,
      settingsVersion: SETTINGS_VERSION,
      updatedAt: ts,
    };
    if (autoSaveTimerRef.current !== null) window.clearTimeout(autoSaveTimerRef.current);
    autoSaveTimerRef.current = window.setTimeout(() => {
      void saveWithRetry(
        "screener filters",
        () => api.saveScreenerSettings(payload),
        {
          onSaved: () => {
            saveCachedScreenerStrategy({ ...applied, sortBy, order, updatedAt: ts });
          },
        },
      ).catch(() => {
        // Error logged & badge updated by saveWithRetry
      });
    }, 320);
    return () => {
      if (autoSaveTimerRef.current !== null) window.clearTimeout(autoSaveTimerRef.current);
    };
  }, [applied, sortBy, order, pageSize]);

  const buildQueryParams = useCallback(
    (source: ScreenerFilters, activeSort: SortKey, activeOrder: "asc" | "desc", page: number, size: number) => {
      const params = new URLSearchParams();
      params.set("timeframe", source.timeframe);
      params.set("page", String(page));
      params.set("page_size", String(size));
      params.set("sort_by", activeSort);
      params.set("order", activeOrder);

      if (source.sector && source.sector !== "All Sectors" && source.sector !== "Any Sector") {
        params.set("sector", source.sector);
      }
      if (source.symbol.trim()) {
        params.set("symbol", source.symbol.trim());
      }
      if (source.minPrice.trim()) {
        params.set("min_price", source.minPrice.trim());
      }
      if (source.maxPrice.trim()) {
        params.set("max_price", source.maxPrice.trim());
      }

      const applyBox = (period: "daily" | "weekly" | "monthly", box: RsiBoxState) => {
        if (!box.active) return;
        const n1 = parseRsiNum(box.min);
        const n2 = parseRsiNum(box.max);
        if (box.op === "over" && n1 !== null) {
          params.set(`min_rsi_${period}`, String(n1));
        } else if (box.op === "under" && n1 !== null) {
          params.set(`max_rsi_${period}`, String(n1));
        } else if (box.op === "between" && n1 !== null && n2 !== null) {
          params.set(`min_rsi_${period}`, String(Math.min(n1, n2)));
          params.set(`max_rsi_${period}`, String(Math.max(n1, n2)));
        }
      };
      applyBox("daily", source.rsiDaily);
      applyBox("weekly", source.rsiWeekly);
      applyBox("monthly", source.rsiMonthly);
      if (source.dividend === "Paid") {
        params.set("min_dividend", "0.01");
      } else if (source.dividend === "HighYield") {
        params.set("min_dividend_yield", "3");
      } else if (source.dividend === "Over5") {
        params.set("min_dividend", "5");
      } else if (source.dividend === "Over10") {
        params.set("min_dividend", "10");
      }
      if (source.volume === "Over100K") params.set("min_volume", "100000");
      else if (source.volume === "Over500K") params.set("min_volume", "500000");
      else if (source.volume === "Over1M") params.set("min_volume", "1000000");
      else if (source.volume === "Over5M") params.set("min_volume", "5000000");

      if (source.percentChange === "Positive") params.set("min_change", "0.01");
      else if (source.percentChange === "Over2") params.set("min_change", "2");
      else if (source.percentChange === "Over5") params.set("min_change", "5");
      else if (source.percentChange === "Negative") params.set("max_change", "-0.01");

      return params;
    },
    [],
  );

  const runScreener = useCallback(
    async (source: ScreenerFilters, activeSort: SortKey, activeOrder: "asc" | "desc", page: number, size: number) => {
      setLoading(true);
      setError("");
      try {
        const params = buildQueryParams(source, activeSort, activeOrder, page, size);
        const result = await api.screener(params);
        setData(result);
        setLastQuotesUpdated(result.last_updated ?? new Date().toISOString());
        setRefreshError(null);
        // Persist last screener result for Chart page watchlist panel
        void saveScreenerResults(result, source, activeSort, activeOrder);
      } catch (err) {
        setData(null);
        setError(err instanceof ApiError ? err.message : "Failed to load screener data.");
      } finally {
        setLoading(false);
      }
    },
    [buildQueryParams],
  );

  useEffect(() => {
    void runScreener(applied, sortBy, order, currentPage, pageSize);
  }, [applied, sortBy, order, currentPage, pageSize, runScreener]);

  // Refresh ALL site symbols across all pages & sectors in ONE batched request (1m while market open, stopped when closed)
  // Preserves scroll position, selected sector, active filters, sort order, and page number
  const refreshVisibleQuotes = useCallback(async () => {
    if (!dataRef.current || dataRef.current.items.length === 0) return;
    try {
      const batch = await api.quotes();
      const bySym = new Map<string, BatchQuoteItem>(
        (batch.items ?? []).map((q) => [q.symbol.toUpperCase(), q]),
      );
      const missingSet = new Set((batch.missing_symbols ?? []).map((s) => s.toUpperCase()));
      setData((prev) => {
        if (!prev) return prev;
        let changed = false;
        const isDaily = (prev.timeframe ?? "daily") === "daily";
        const nextItems = prev.items.map((item) => {
          const sym = item.symbol.toUpperCase();
          const q = bySym.get(sym);
          const isUnavailable =
            missingSet.has(sym) ||
            !q ||
            q.freshness_status === "UNAVAILABLE" ||
            !Number.isFinite(q.price) ||
            q.price <= 0;

          if (isUnavailable) {
            if (item.no_data && item.freshness_status === "UNAVAILABLE") return item;
            changed = true;
            return {
              ...item,
              no_data: true,
              freshness_status: "UNAVAILABLE" as const,
            };
          }

          const nextPrice = isDaily ? q.price : item.price;
          const nextPct = isDaily ? q.change_pct : item.change_pct;
          const nextVol = isDaily ? (q.volume ?? item.volume) : item.volume;
          const nextChg = isDaily ? (q.change ?? item.change) : item.change;
          if (
            !item.no_data &&
            item.price === nextPrice &&
            item.spot_price === q.price &&
            item.change_pct === nextPct &&
            item.volume === nextVol &&
            item.updated_at === (q.updated_at ?? item.updated_at) &&
            item.freshness_status === (q.freshness_status ?? item.freshness_status)
          ) {
            return item;
          }
          changed = true;
          return {
            ...item,
            spot_price: q.price,
            daily_price: q.price,
            price: nextPrice,
            change: nextChg,
            change_pct: nextPct,
            volume: nextVol,
            updated_at: q.updated_at ?? item.updated_at,
            freshness_status: q.freshness_status ?? item.freshness_status,
            no_data: false,
          };
        });
        if (!changed && prev.last_updated === (batch.last_updated ?? prev.last_updated)) {
          return prev;
        }
        return {
          ...prev,
          items: changed ? nextItems : prev.items,
          last_updated: batch.last_updated ?? prev.last_updated,
        };
      });
      setLastQuotesUpdated(batch.last_updated ?? new Date().toISOString());
      setRefreshError(null);
    } catch {
      setRefreshError(`Could not refresh (${formatTimeHHMM()})`);
    }
  }, []);

  usePolling(refreshVisibleQuotes);

  const handleTimeframeSelect = (nextTf: TimeframeOption) => {
    setTfMenuOpen(false);
    const updated: ScreenerFilters = { ...filters, timeframe: nextTf };
    setFilters(updated);
    setApplied(updated);
    setCurrentPage(1);
    setStatusMessage("");
  };

  const handleApply = () => {
    setApplied({ ...filters });
    setCurrentPage(1);
    setStatusMessage("");
  };

  const handleReset = () => {
    const cleanReset: ScreenerFilters = {
      ...DEFAULT_FILTERS,
      rsiDaily: { ...DEFAULT_RSI_BOX },
      rsiWeekly: { ...DEFAULT_RSI_BOX },
      rsiMonthly: { ...DEFAULT_RSI_BOX },
    };
    setFilters(cleanReset);
    setApplied(cleanReset);
    setOpenRsiBox(null);
    setSortBy("change_pct");
    setOrder("desc");
    setCurrentPage(1);
    setPageSize(50);
    setStatusMessage("Filters cleared.");
  };

  const updateRsiBox = (field: RsiBoxField, nextBox: RsiBoxState, immediate = true) => {
    setFilters((prev) => {
      const next = { ...prev, [field]: nextBox };
      if (immediate) {
        if (rsiApplyTimerRef.current !== null) window.clearTimeout(rsiApplyTimerRef.current);
        setApplied(next);
        setCurrentPage(1);
      } else {
        if (rsiApplyTimerRef.current !== null) window.clearTimeout(rsiApplyTimerRef.current);
        rsiApplyTimerRef.current = window.setTimeout(() => {
          setApplied(next);
          setCurrentPage(1);
        }, 250);
      }
      return next;
    });
    setStatusMessage("");
  };

  const handleSaveStrategy = async () => {
    const cleanName = strategyName.trim() || `Strategy ${savedStrategies.length + 1}`;
    const newEntry: NamedScreenerStrategy = {
      id: `strat-${Date.now()}`,
      name: cleanName,
      filters: { ...filters },
      sortBy,
      order,
      updatedAt: Date.now(),
    };
    const prevStrategies = savedStrategies;
    const nextList = [newEntry, ...prevStrategies.filter((s) => s.name.toLowerCase() !== cleanName.toLowerCase())];
    setSavedStrategies(nextList);
    setStrategyName("");
    setApplied(filters);
    setCurrentPage(1);
    const payload = {
      savedStrategies: nextList,
      settingsVersion: SETTINGS_VERSION,
      updatedAt: Date.now(),
    };
    try {
      await saveWithRetry("screener save strategy", () => api.saveScreenerSettings(payload));
      setStatusMessage(`Saved strategy "${cleanName}".`);
    } catch (cause) {
      setSavedStrategies(prevStrategies);
      setStatusMessage(`Could not save strategy "${cleanName}": ${formatSaveErrorReason(cause)}`);
    }
  };

  const handleLoadStrategy = (entry: NamedScreenerStrategy) => {
    setFilters(entry.filters);
    setApplied(entry.filters);
    setSortBy(entry.sortBy);
    setOrder(entry.order);
    setCurrentPage(1);
    setStatusMessage(`Loaded strategy "${entry.name}".`);
  };

  const handleDeleteStrategy = async (id: string) => {
    const prevStrategies = savedStrategies;
    const nextList = prevStrategies.filter((s) => s.id !== id);
    setSavedStrategies(nextList);
    try {
      await saveWithRetry("screener delete strategy", () =>
        api.saveScreenerSettings({ savedStrategies: nextList, settingsVersion: SETTINGS_VERSION }),
      );
    } catch {
      setSavedStrategies(prevStrategies);
    }
  };

  const handleApplyAbove60Preset = () => {
    const preset: ScreenerFilters = {
      ...filters,
      rsiDaily: { active: true, op: "over", min: "60", max: "70" },
      rsiWeekly: { active: true, op: "over", min: "60", max: "70" },
      rsiMonthly: { active: true, op: "over", min: "60", max: "70" },
    };
    setFilters(preset);
    setApplied(preset);
    setCurrentPage(1);
    setStatusMessage('Applied preset: Daily/Weekly/Monthly RSI "Above 60".');
  };

  const SCREENER_RESULTS_STORAGE_PREFIX = "psa_screener_results_v1:";

  function screenerResultsStorageKey(): string {
    const email = localStorage.getItem("psa_email")?.trim().toLowerCase() || "guest";
    return `${SCREENER_RESULTS_STORAGE_PREFIX}${email}`;
  }

  interface SavedScreenerResult {
    symbols: string[];
    filters: ScreenerFilters;
    sortBy: SortKey;
    order: "asc" | "desc";
    summary: string;
    count: number;
    updatedAt: number;
    asOf: string | null;
  }

  async function saveScreenerResults(
    result: ScreenerResponse,
    filters: ScreenerFilters,
    sortBy: SortKey,
    order: "asc" | "desc",
  ): Promise<void> {
    const payload: SavedScreenerResult = {
      symbols: (result.items ?? []).map((s) => s.symbol.toUpperCase()),
      filters,
      sortBy,
      order,
      summary: activeSummaryText,
      count: result.total ?? (result.items ?? []).length,
      updatedAt: Date.now(),
      asOf: result.last_updated ?? null,
    };
    try {
      const serialized = JSON.stringify(payload);
      localStorage.setItem(screenerResultsStorageKey(), serialized);
      void saveWithRetry(
        "screener results",
        () => api.savePreferences({ screener_results: serialized }),
      ).catch(() => {
        // DB save may fail if offline; localStorage copy remains
      });
    } catch {
      // Ignore storage errors
    }
  }

  const handleToggleStockStar = (symbol: string) => {
    const upper = symbol.trim().toUpperCase();
    const currentlyFav = favoriteStocks.has(upper);
    setFavoriteStocks((prev) => {
      const next = new Set(prev);
      if (currentlyFav) next.delete(upper);
      else next.add(upper);
      return next;
    });
    void saveWithRetry(
      `screener stock star ${upper}`,
      () => api.toggleFavoriteStock(upper, !currentlyFav),
      {
        onSaved: (res) => {
          setFavoriteStocks(new Set((res.favorite_stocks ?? []).map((s) => s.toUpperCase())));
        },
      },
    ).catch(() => {
      setFavoriteStocks((prev) => {
        const next = new Set(prev);
        if (currentlyFav) next.add(upper);
        else next.delete(upper);
        return next;
      });
    });
  };

  const handleToggleSectorStar = (sectorName: string) => {
    if (!sectorName || sectorName === "All Sectors" || sectorName === "Any Sector") return;
    const isFav = favoriteSectors.includes(sectorName);
    void saveWithRetry(
      `screener sector star ${sectorName}`,
      () => api.toggleFavoriteSector(sectorName, !isFav),
      {
        onSaved: (res) => {
          setFavoriteSectors(res.favorite_sectors ?? []);
        },
      },
    ).catch(() => {});
  };

  const handleExportCsv = async () => {
    if (!data?.items.length) return;
    setExportingCsv(true);
    setError("");
    try {
      const pageSizeForExport = 200;
      const firstPage = await api.screener(buildQueryParams(applied, sortBy, order, 1, pageSizeForExport));
      const itemsBySymbol = new Map(firstPage.items.map((item) => [item.symbol.toUpperCase(), item]));
      const total = Math.max(firstPage.total ?? firstPage.items.length, firstPage.items.length);
      const maxPages = Math.ceil(total / pageSizeForExport) + 1;
      for (let page = 2; itemsBySymbol.size < total && page <= maxPages; page += 1) {
        const result = await api.screener(buildQueryParams(applied, sortBy, order, page, pageSizeForExport));
        const previousSize = itemsBySymbol.size;
        for (const item of result.items) itemsBySymbol.set(item.symbol.toUpperCase(), item);
        if (itemsBySymbol.size === previousSize) {
          throw new Error(`The API returned ${itemsBySymbol.size} of ${total} matching stocks; export was cancelled rather than creating a partial file.`);
        }
      }
      const items = Array.from(itemsBySymbol.values());
      if (items.length < total) {
        throw new Error(`The API returned ${items.length} of ${total} matching stocks; export was cancelled rather than creating a partial file.`);
      }
      const tfMeta = TIMEFRAME_META[applied.timeframe];
      downloadCsv(
        `psx_screener_${applied.timeframe}.csv`,
        [
          "Symbol",
          "Stock Name",
          "Sector",
          tfMeta.priceLabel,
          "Change %",
          "Volume",
          "RSI (D)",
          "RSI (W)",
          "RSI (M)",
          "Last Dividend Amount",
          "Last Dividend Date",
          "Next Dividend",
          "Last Earning Date",
          "Next Earning Date",
        ],
        items.map((stock) => [
          stock.symbol,
          stock.name,
          stock.sector,
          stock.price,
          stock.change_pct,
          stock.volume,
          stock.rsi_daily ?? "N/A",
          stock.rsi_weekly ?? "N/A",
          stock.rsi_monthly ?? "N/A",
          stock.last_dividend_amount ?? stock.latest_dividend ?? "",
          stock.last_dividend_date ?? "",
          stock.next_dividend_date ? `${stock.next_dividend_date}${stock.next_dividend_amount != null ? ` (${stock.next_dividend_amount})` : ""}` : "Not Announced",
          stock.last_earning_date ?? "",
          stock.next_earning_date ?? "Not Announced",
        ]),
      );
    } catch (cause) {
      setError(cause instanceof Error ? `CSV export failed: ${cause.message}` : "CSV export failed.");
    } finally {
      setExportingCsv(false);
    }
  };

  const handleSortClick = (key: SortKey) => {
    if (sortBy === key) {
      setOrder((prev) => (prev === "desc" ? "asc" : "desc"));
    } else {
      setSortBy(key);
      setOrder(key === "symbol" ? "asc" : "desc");
    }
    setCurrentPage(1);
  };

  const renderSortIcon = (key: SortKey) => {
    if (sortBy !== key) return <ArrowUpDown size={12} className="screener-sort-idle" />;
    return order === "asc" ? <ArrowUp size={12} className="screener-sort-active" /> : <ArrowDown size={12} className="screener-sort-active" />;
  };

  const sectorOptions = useMemo(() => {
    if (data?.sectors && data.sectors.length > 0) return data.sectors;
    return FALLBACK_SECTORS;
  }, [data]);

  const items = data?.items ?? [];
  const totalItems = data?.total ?? items.length;
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
  const safePage = Math.min(currentPage, totalPages);

  const paginatedItems = useMemo(() => {
    const startIdx = (safePage - 1) * pageSize;
    return items.slice(startIdx, startIdx + pageSize);
  }, [items, safePage, pageSize]);
  visibleSymbolsRef.current = paginatedItems.map((s) => s.symbol);

  const startNum = totalItems === 0 ? 0 : (safePage - 1) * pageSize + 1;
  const endNum = Math.min(safePage * pageSize, totalItems);

  const pageNumbers = useMemo(() => {
    const pages: number[] = [];
    const maxVisible = 5;
    let start = Math.max(1, safePage - 2);
    const end = Math.min(totalPages, start + maxVisible - 1);
    if (end - start < maxVisible - 1) {
      start = Math.max(1, end - maxVisible + 1);
    }
    for (let i = start; i <= end; i++) pages.push(i);
    return pages;
  }, [safePage, totalPages]);

  const activeTfMeta = TIMEFRAME_META[applied.timeframe];

  const activeSummaryText = useMemo(() => {
    const parts: string[] = [`Timeframe: ${activeTfMeta.label} (${activeTfMeta.shortNote})`];
    for (const def of RSI_BOX_DEFS) {
      if (applied[def.field].active) parts.push(`${def.label}: ${formatRsiTriggerText(applied[def.field])}`);
    }
    if (applied.sector !== "All Sectors") parts.push(`Sector: ${applied.sector}`);
    if (applied.symbol.trim()) parts.push(`Search: "${applied.symbol.trim().toUpperCase()}"`);
    if (applied.dividend !== "Any") parts.push("Dividend Active");
    if (applied.volume !== "Any") parts.push(`Volume Filter Active`);
    if (applied.percentChange !== "Any") parts.push(`% Change Active`);
    return parts.join(" · ");
  }, [activeTfMeta, applied]);

  return (
    <div className="screener-page-container">
      {/* Top Header */}
      <div className="screener-header-row">
        <div className="screener-title-flex">
          <div className="screener-icon-wrap">
            <Search size={22} color="#10b981" />
          </div>
          <div>
            <h1 className="screener-title">Stock Screener</h1>
            <p className="screener-subtitle">Filter PSX equities across selectable timeframe metrics, dividends & earnings dates</p>
          </div>
        </div>

        <div className="screener-actions-flex">
          <button type="button" className="screener-btn-reset" onClick={handleApplyAbove60Preset} title="Apply Daily, Weekly & Monthly RSI Above 60 preset">
            Preset: RSI &gt; 60
          </button>
          <button type="button" className="screener-btn-reset" onClick={handleReset}>
            <RotateCcw size={14} /> Reset Filters
          </button>
          <button type="button" className="screener-btn-apply" onClick={handleApply}>
            <Filter size={14} /> Apply Filters
          </button>
          <input
            type="text"
            className="range-input screener-strategy-input"
            placeholder="Strategy name..."
            value={strategyName}
            onChange={(e) => setStrategyName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                void handleSaveStrategy();
              }
            }}
          />
          <button type="button" className="screener-btn-save-strategy" onClick={handleSaveStrategy} title="Save filters as reusable strategy">
            <Bookmark size={14} /> Save Strategy
          </button>
          <button type="button" className="screener-btn-reset" onClick={() => void handleExportCsv()} title="Download all matching results" disabled={exportingCsv || !data?.items.length}>
            <Download size={14} /> {exportingCsv ? "Exporting…" : "Export CSV"}
          </button>
        </div>
      </div>

      {savedStrategies.length > 0 && (
        <div className="screener-strategies-bar">
          <span className="screener-strategies-label">Saved Strategies:</span>
          {savedStrategies.map((st) => (
            <div key={st.id} className="screener-strategy-chip">
              <button type="button" className="screener-strategy-load" onClick={() => handleLoadStrategy(st)}>
                <Bookmark size={12} />
                <span>{st.name}</span>
              </button>
              <button
                type="button"
                className="screener-strategy-del"
                onClick={() => void handleDeleteStrategy(st.id)}
                title={`Delete ${st.name}`}
                aria-label={`Delete ${st.name}`}
              >
                <X size={11} />
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Top Filter Panel */}
      <section className="filter-options-card">
        <div className="filter-card-heading">
          <Filter size={16} color="#10b981" />
          <span className="filter-card-title">Filter Options</span>
          {statusMessage && <span className="screener-status-inline">{statusMessage}</span>}
        </div>

        <div className="filter-columns-grid screener-filters-four-col" ref={rsiGridRef}>
          {/* 1. Real Clickable Timeframe Dropdown (NOT static plain text) */}
          <div className="filter-field-group" ref={tfMenuRef}>
            <label className="filter-label">
              Timeframe
              <span title="Click to open Monthly, Weekly, or Daily timeframe selector">
                <Info size={12} className="info-icon" />
              </span>
            </label>
            <div className="screener-tf-dropdown">
              <button
                type="button"
                id="screener-timeframe-trigger"
                className={`screener-tf-trigger ${tfMenuOpen ? "open" : ""}`}
                aria-haspopup="listbox"
                aria-expanded={tfMenuOpen}
                onClick={() => setTfMenuOpen((open) => !open)}
              >
                <span className="screener-tf-trigger-text">
                  <strong>{TIMEFRAME_META[filters.timeframe].label}</strong>
                  <small>{TIMEFRAME_META[filters.timeframe].priceLabel}</small>
                </span>
                <ChevronDown size={16} className={`screener-tf-chevron ${tfMenuOpen ? "rotated" : ""}`} />
              </button>

              {tfMenuOpen && (
                <div className="screener-tf-menu" role="listbox" aria-label="Select Timeframe">
                  {TIMEFRAME_CHOICES.map((choice) => {
                    const meta = TIMEFRAME_META[choice];
                    const selected = filters.timeframe === choice;
                    return (
                      <button
                        key={choice}
                        type="button"
                        role="option"
                        aria-selected={selected}
                        data-timeframe={choice}
                        className={`screener-tf-option ${selected ? "selected" : ""}`}
                        onClick={() => handleTimeframeSelect(choice)}
                      >
                        <div className="screener-tf-option-main">
                          <span className="screener-tf-option-title">{meta.label}</span>
                          <span className="screener-tf-option-sub">{meta.description}</span>
                        </div>
                        {selected && <Check size={15} color="#10b981" />}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          {/* 2–4. Three Independent RSI Filter Boxes (Daily RSI, Weekly RSI, Monthly RSI) */}
          {RSI_BOX_DEFS.map((def) => {
            const box = filters[def.field];
            const isOpen = openRsiBox === def.field;
            return (
              <div className="filter-field-group rsi-box-wrap" key={def.field}>
                <label className="filter-label" htmlFor={`screener-rsi-${def.id}-btn`}>
                  {def.label}
                  <span title={`Filter by ${def.label} independently`}>
                    <Info size={12} className="info-icon" />
                  </span>
                </label>
                <div className="rsi-box-row">
                  <button
                    type="button"
                    className={`rsi-clear-btn ${box.active ? "is-active" : ""}`}
                    onClick={() => updateRsiBox(def.field, { ...box, active: false }, true)}
                    title={`Reset ${def.label} to Any`}
                    aria-label={`Clear ${def.label}`}
                  >
                    −
                  </button>
                  <button
                    type="button"
                    id={`screener-rsi-${def.id}-btn`}
                    className={`rsi-trigger-btn ${isOpen ? "open" : ""} ${box.active ? "active" : ""}`}
                    aria-haspopup="dialog"
                    aria-expanded={isOpen}
                    onClick={() => setOpenRsiBox((prev) => (prev === def.field ? null : def.field))}
                  >
                    <span>{formatRsiTriggerText(box)}</span>
                    <ChevronDown size={14} className={isOpen ? "rotated" : ""} />
                  </button>
                </div>

                {isOpen && (
                  <div className="rsi-popover-panel" role="dialog" aria-label={`${def.label} Filter`}>
                    <div className="rsi-popover-controls">
                      <select
                        className="rsi-op-select"
                        aria-label={`${def.label} operator`}
                        value={box.op}
                        onChange={(e) => {
                          const nextOp = e.target.value as RsiOperator;
                          const nextBox: RsiBoxState =
                            nextOp === "between"
                              ? { active: true, op: "between", min: box.min || "40", max: box.max || "60" }
                              : nextOp === "under"
                              ? { active: true, op: "under", min: box.op === "over" && !box.active ? "40" : box.min || "40", max: box.max }
                              : { active: true, op: "over", min: box.min || "60", max: box.max };
                          updateRsiBox(def.field, nextBox, true);
                        }}
                      >
                        <option value="over">Over</option>
                        <option value="under">Under</option>
                        <option value="between">Between</option>
                      </select>

                      <input
                        type="number"
                        min={0}
                        max={100}
                        step={1}
                        className="rsi-num-input"
                        aria-label={box.op === "between" ? `${def.label} min value` : `${def.label} value`}
                        value={box.min}
                        onChange={(e) =>
                          updateRsiBox(
                            def.field,
                            { ...box, active: e.target.value.trim() !== "", min: e.target.value },
                            false,
                          )
                        }
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            updateRsiBox(def.field, { ...box, active: box.min.trim() !== "" }, true);
                            setOpenRsiBox(null);
                          }
                        }}
                      />

                      {box.op === "between" && (
                        <>
                          <span className="rsi-between-sep">–</span>
                          <input
                            type="number"
                            min={0}
                            max={100}
                            step={1}
                            className="rsi-num-input"
                            aria-label={`${def.label} max value`}
                            value={box.max}
                            onChange={(e) =>
                              updateRsiBox(
                                def.field,
                                { ...box, active: box.min.trim() !== "" && e.target.value.trim() !== "", max: e.target.value },
                                false,
                              )
                            }
                            onKeyDown={(e) => {
                              if (e.key === "Enter") {
                                updateRsiBox(
                                  def.field,
                                  { ...box, active: box.min.trim() !== "" && box.max.trim() !== "" },
                                  true,
                                );
                                setOpenRsiBox(null);
                              }
                            }}
                          />
                        </>
                      )}
                    </div>

                    <div className="rsi-readback-line">
                      &ldquo;{formatRsiReadback(def.label, box)}&rdquo;
                    </div>

                    <div className="rsi-preset-list">
                      {RSI_PRESETS.map((preset) => (
                        <button
                          key={preset.label}
                          type="button"
                          className={`rsi-preset-item ${
                            box.active && box.op === preset.op && box.min === preset.val ? "selected" : ""
                          }`}
                          onClick={() => {
                            updateRsiBox(
                              def.field,
                              { ...box, active: true, op: preset.op, min: preset.val },
                              true,
                            );
                            setOpenRsiBox(null);
                          }}
                        >
                          {preset.label}
                        </button>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            );
          })}

          {/* 3. Sector Dropdown */}
          <div className="filter-field-group">
            <label className="filter-label" htmlFor="screener-sector-select">
              Sectors
              {filters.sector !== "All Sectors" && (
                <button
                  type="button"
                  className={`tv-wl-star-btn ${favoriteSectors.includes(filters.sector) ? "is-fav" : ""}`}
                  style={{ marginLeft: 6 }}
                  onClick={() => handleToggleSectorStar(filters.sector)}
                  title={favoriteSectors.includes(filters.sector) ? `Unstar ${filters.sector}` : `Star ${filters.sector}`}
                >
                  <Star size={12} fill={favoriteSectors.includes(filters.sector) ? "#eab308" : "none"} />
                </button>
              )}
            </label>
            <select
              id="screener-sector-select"
              className="filter-select"
              value={filters.sector}
              onChange={(e) => {
                const next = { ...filters, sector: e.target.value };
                setFilters(next);
                setApplied(next);
                setCurrentPage(1);
              }}
            >
              <option value="All Sectors">Any Sector</option>
              {favoriteSectors.length > 0 && (
                <optgroup label="Favorite Sectors">
                  {favoriteSectors.map((sec) => (
                    <option key={`fav-${sec}`} value={sec}>
                      ★ {sec}
                    </option>
                  ))}
                </optgroup>
              )}
              <optgroup label="GICS Sector Groups">
                {GICS_SECTOR_GROUPS.filter((g) => !favoriteSectors.includes(g.value)).map((grp) => (
                  <option key={`gics-${grp.value}`} value={grp.value}>
                    {grp.label}
                  </option>
                ))}
              </optgroup>
              <optgroup label="PSX Sectors">
                {sectorOptions
                  .filter((sec) => !favoriteSectors.includes(sec))
                  .map((sec) => (
                    <option key={sec} value={sec}>
                      {sec}
                    </option>
                  ))}
              </optgroup>
            </select>
          </div>

          {/* 4. Dividend Filter */}
          <div className="filter-field-group">
            <label className="filter-label" htmlFor="screener-dividend-select">
              Dividend
            </label>
            <select
              id="screener-dividend-select"
              className="filter-select"
              value={filters.dividend}
              onChange={(e) => setFilters({ ...filters, dividend: e.target.value })}
            >
              <option value="Any">Any</option>
              <option value="Paid">Has Dividend (&gt; 0)</option>
              <option value="HighYield">High Yield (&gt; 3%)</option>
              <option value="Over5">&gt; Rs. 5</option>
              <option value="Over10">&gt; Rs. 10</option>
            </select>
          </div>

          {/* 5. Price Range */}
          <div className="filter-field-group">
            <label className="filter-label">Price Range (PKR)</label>
            <div className="dual-input-range">
              <input
                type="number"
                className="range-input"
                placeholder="Min Price"
                value={filters.minPrice}
                onChange={(e) => setFilters({ ...filters, minPrice: e.target.value })}
              />
              <span className="range-sep">-</span>
              <input
                type="number"
                className="range-input"
                placeholder="Max Price"
                value={filters.maxPrice}
                onChange={(e) => setFilters({ ...filters, maxPrice: e.target.value })}
              />
            </div>
          </div>

          {/* 6. Volume */}
          <div className="filter-field-group">
            <label className="filter-label" htmlFor="screener-volume-select">
              Volume
            </label>
            <select
              id="screener-volume-select"
              className="filter-select"
              value={filters.volume}
              onChange={(e) => setFilters({ ...filters, volume: e.target.value })}
            >
              <option value="Any">Any</option>
              <option value="Over100K">&gt; 100K</option>
              <option value="Over500K">&gt; 500K</option>
              <option value="Over1M">&gt; 1M</option>
              <option value="Over5M">&gt; 5M</option>
            </select>
          </div>

          {/* 7. % Change */}
          <div className="filter-field-group">
            <label className="filter-label" htmlFor="screener-change-select">
              % Change
            </label>
            <select
              id="screener-change-select"
              className="filter-select"
              value={filters.percentChange}
              onChange={(e) => setFilters({ ...filters, percentChange: e.target.value })}
            >
              <option value="Any">Any</option>
              <option value="Positive">Positive (&gt; 0%)</option>
              <option value="Over2">Gainers (&gt; +2%)</option>
              <option value="Over5">Big Gainers (&gt; +5%)</option>
              <option value="Negative">Negative (&lt; 0%)</option>
            </select>
          </div>

          {/* 8. Search Stock */}
          <div className="filter-field-group">
            <label className="filter-label" htmlFor="screener-symbol-search">
              Search Stock
            </label>
            <input
              id="screener-symbol-search"
              type="text"
              className="range-input"
              placeholder="Symbol or company..."
              value={filters.symbol}
              onChange={(e) => setFilters({ ...filters, symbol: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleApply();
              }}
            />
          </div>
        </div>

        {/* Single active timeframe banner */}
        <div className="filter-info-banner">
          <Info size={16} color="#10b981" />
          <span>{activeSummaryText}</span>
        </div>
      </section>

      {/* Bottom Results Panel */}
      <section className="screener-results-card">
        <div className="results-header-bar">
          <div className="results-count-title">
            <Filter size={16} color="#10b981" />
            <h2>Search Results ({totalItems} Stocks)</h2>
            <span className="screener-active-tf-pill">{activeTfMeta.priceLabel}</span>
          </div>
          <div className="results-meta-timestamp">
            {refreshError || schedule.dataSourceUnavailable || data?.freshness_status === "UNAVAILABLE" ? (
              <span className="screener-refresh-error">
                {formatDataUnavailableLabel(lastQuotesUpdated ?? data?.last_updated ?? schedule.lastUpdated)}
              </span>
            ) : !schedule.marketIsOpen ? (
              <span>{formatMarketClosedLabel(lastQuotesUpdated ?? data?.last_updated ?? schedule.lastUpdated)}</span>
            ) : (
              <span>
                Last updated: {formatTimeHHMM(lastQuotesUpdated ?? data?.last_updated)} PKT
              </span>
            )}
            <button
              type="button"
              className="refresh-icon-btn"
              onClick={() => runScreener(applied, sortBy, order, safePage, pageSize)}
              title="Refresh screener"
            >
              <RefreshCw size={14} className={loading ? "spin" : ""} />
            </button>
          </div>
        </div>

        {loading && !data ? (
          <div className="screener-state-box">
            <LoadingState label={`Loading ${activeTfMeta.label} screener data...`} />
          </div>
        ) : error ? (
          <div className="screener-state-box">
            <ErrorState message={error} retry={() => runScreener(applied, sortBy, order, safePage, pageSize)} />
          </div>
        ) : paginatedItems.length === 0 ? (
          <div className="screener-state-box">
            <p className="muted-note">No stocks matched your current filter criteria.</p>
            <button type="button" className="screener-btn-reset" style={{ marginTop: 12 }} onClick={handleReset}>
              Clear All Filters
            </button>
          </div>
        ) : (
          <div className="screener-table-scroll">
            <table className="screener-main-table screener-wide-table">
              <thead>
                <tr>
                  <th className="screener-th-sortable" onClick={() => handleSortClick("symbol")}>
                    <span className="screener-th-inner">Stock Name {renderSortIcon("symbol")}</span>
                  </th>
                  <th>Sectors</th>
                  <th className="screener-th-sortable" onClick={() => handleSortClick("price")}>
                    <span className="screener-th-inner">{activeTfMeta.priceLabel} {renderSortIcon("price")}</span>
                  </th>
                  <th className="screener-th-sortable" onClick={() => handleSortClick("volume")}>
                    <span className="screener-th-inner">Volume {renderSortIcon("volume")}</span>
                  </th>
                  <th className="screener-th-sortable" onClick={() => handleSortClick("rsi_daily")}>
                    <span className="screener-th-inner">RSI {renderSortIcon("rsi_daily")}</span>
                  </th>
                  <th className="screener-th-sortable" onClick={() => handleSortClick("rsi_weekly")}>
                    <span className="screener-th-inner">RSI (W) {renderSortIcon("rsi_weekly")}</span>
                  </th>
                  <th className="screener-th-sortable" onClick={() => handleSortClick("rsi_monthly")}>
                    <span className="screener-th-inner">RSI (M) {renderSortIcon("rsi_monthly")}</span>
                  </th>
                  <th>Last Dividend</th>
                  <th>Next Dividend</th>
                  <th>Last Earning Date</th>
                  <th>Next Earning Date</th>
                  <th style={{ textAlign: "right" }}>Action</th>
                </tr>
              </thead>
              <tbody>
                {paginatedItems.map((stock) => {
                  const lastDivAmt = stock.last_dividend_amount ?? stock.latest_dividend ?? null;
                  const lastDivDate = formatShortDate(stock.last_dividend_date);
                  const nextDivDate = formatShortDate(stock.next_dividend_date);
                  const lastEarnDate = formatShortDate(stock.last_earning_date);
                  const nextEarnDate = formatShortDate(stock.next_earning_date);
                  const positive = (stock.change_pct ?? 0) >= 0;

                  return (
                    <tr key={stock.symbol} className="screener-row-hover">
                      {/* 1. Stock Name */}
                      <td>
                        <div className="screener-stock-cell-row">
                          <button
                            type="button"
                            className={`tv-wl-star-btn ${favoriteStocks.has(stock.symbol.toUpperCase()) ? "is-fav" : ""}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              handleToggleStockStar(stock.symbol);
                            }}
                            title={favoriteStocks.has(stock.symbol.toUpperCase()) ? `Unstar ${stock.symbol}` : `Star ${stock.symbol}`}
                            aria-label={`Star ${stock.symbol}`}
                          >
                            <Star size={12} fill={favoriteStocks.has(stock.symbol.toUpperCase()) ? "#eab308" : "none"} />
                          </button>
                          <div className="screener-stock-cell" onClick={() => navigate(`/stocks/${stock.symbol}`)}>
                            <span className="symbol-cell-strong">{stock.symbol}</span>
                            <span className="screener-company-sub" title={stock.name}>
                              {stock.name}
                            </span>
                          </div>
                        </div>
                      </td>

                      {/* 2. Sectors */}
                      <td>
                        <span className="screener-sector-badge" title={stock.sector}>
                          {stock.sector}
                        </span>
                      </td>

                      {/* 3. Stock Price (Monthly / Weekly / Daily responsive) */}
                      <td>
                        <div className="screener-price-cell-wrap">
                          {hasNoQuoteData(stock) ? (
                            <>
                              <span className="price-cell muted">No data</span>
                              <span className="screener-chg-sub">—</span>
                            </>
                          ) : (
                            <>
                              <span className="price-cell">Rs. {formatNumber(stock.price)}</span>
                              <span className={`screener-chg-sub ${positive ? "pos" : "neg"}`}>
                                {positive ? "+" : ""}
                                {stock.change_pct.toFixed(2)}%
                              </span>
                            </>
                          )}
                        </div>
                      </td>

                      {/* 4. Volume */}
                      <td className="volume-cell">{formatVolumeShort(stock.volume)}</td>

                      {/* 5–7. Real Daily, Weekly & Monthly RSI columns (N/A if insufficient history) */}
                      {[stock.rsi_daily, stock.rsi_weekly, stock.rsi_monthly].map((val, rIdx) => (
                        <td key={rIdx}>
                          {val !== null && val !== undefined ? (
                            <span className={`screener-rsi-pill ${val >= 60 ? "above60" : "below60"}`}>
                              {val.toFixed(1)}
                            </span>
                          ) : (
                            <span className="screener-muted-cell">N/A</span>
                          )}
                        </td>
                      ))}

                      {/* 6. Last Dividend (how much / when) */}
                      <td>
                        {lastDivAmt !== null && lastDivAmt > 0 ? (
                          <div className="screener-corp-cell">
                            <span className="screener-corp-primary">Rs. {formatNumber(lastDivAmt)}</span>
                            <span className="screener-corp-secondary">
                              {lastDivDate ?? stock.last_dividend_note ?? "Trailing 12M"}
                            </span>
                          </div>
                        ) : (
                          <span className="screener-muted-cell">—</span>
                        )}
                      </td>

                      {/* 7. Next Dividend (when / how much) */}
                      <td>
                        {nextDivDate ? (
                          <div className="screener-corp-cell">
                            <span className="screener-corp-primary screener-upcoming-text">{nextDivDate}</span>
                            <span className="screener-corp-secondary">
                              {stock.next_dividend_amount != null
                                ? `Rs. ${formatNumber(stock.next_dividend_amount)}`
                                : stock.next_dividend_note ?? "Announced"}
                            </span>
                          </div>
                        ) : (
                          <span className="screener-muted-cell">Not Announced</span>
                        )}
                      </td>

                      {/* 8. Last Earning Date */}
                      <td>
                        {lastEarnDate ? (
                          <div className="screener-corp-cell" title={stock.last_earning_note ?? undefined}>
                            <span className="screener-corp-primary">{lastEarnDate}</span>
                            <span className="screener-corp-secondary">Results Filed</span>
                          </div>
                        ) : (
                          <span className="screener-muted-cell">—</span>
                        )}
                      </td>

                      {/* 9. Next Earning Date */}
                      <td>
                        {nextEarnDate ? (
                          <div className="screener-corp-cell" title={stock.next_earning_note ?? undefined}>
                            <span className="screener-corp-primary screener-upcoming-text">{nextEarnDate}</span>
                            <span className="screener-corp-secondary">{stock.next_earning_note ?? "Scheduled"}</span>
                          </div>
                        ) : (
                          <span className="screener-muted-cell">Not Announced</span>
                        )}
                      </td>

                      {/* 10. Action */}
                      <td style={{ textAlign: "right" }}>
                        <button
                          type="button"
                          className="screener-view-btn"
                          onClick={() => navigate(`/stocks/${stock.symbol}`)}
                        >
                          View
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {/* Pagination Bar — 50 stocks per page */}
        <div className="screener-pagination-bar">
          <div className="pagination-info-text">
            Showing {startNum} to {endNum} of {totalItems} stocks ({pageSize} per page)
          </div>

          <div className="pagination-numbers-wrap">
            <button
              type="button"
              className="page-nav-arrow"
              disabled={safePage <= 1}
              onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
              aria-label="Previous Page"
            >
              <ChevronLeft size={14} />
            </button>

            {pageNumbers.map((num) => (
              <button
                key={num}
                type="button"
                className={`page-num-btn ${safePage === num ? "active-green" : ""}`}
                onClick={() => setCurrentPage(num)}
              >
                {num}
              </button>
            ))}

            <button
              type="button"
              className="page-nav-arrow"
              disabled={safePage >= totalPages}
              onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
              aria-label="Next Page"
            >
              <ChevronRight size={14} />
            </button>

            <div className="page-size-selector">
              <select
                value={pageSize}
                onChange={(e) => {
                  setPageSize(Number(e.target.value));
                  setCurrentPage(1);
                }}
                aria-label="Rows per page"
              >
                <option value={50}>50 / page</option>
                <option value={100}>100 / page</option>
                <option value={25}>25 / page</option>
              </select>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
