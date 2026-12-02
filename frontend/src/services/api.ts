import type {
  BatchQuotesResponse,
  HealthStatus,
  HistoryResponse,
  MarketOverview,
  PriceAlertItem,
  ScreenerResponse,
  Sector,
  SectorReturnsResponse,
  Stock,
  StockDetail,
  UserPreferencesPayload,
  WatchlistGroup,
} from "../types";

const LOCAL_API_HOST_RE = /^https?:\/\/(localhost|127\.0\.0\.1)(:|\/|$)/i;

export function resolveApiBaseUrl(): string {
  const configured = (import.meta.env.VITE_API_URL ?? "").trim();
  if (import.meta.env.PROD) {
    if (!configured || LOCAL_API_HOST_RE.test(configured)) {
      return "/api";
    }
    return configured;
  }
  return configured || "http://localhost:8000/api";
}

const API_URL = resolveApiBaseUrl();
const inFlightGets = new Map<string, Promise<unknown>>();
const responseCache = new Map<string, unknown>();
const MAX_CACHE_ENTRIES = 200;
const SESSION_CACHE_PREFIX = "psa_api_cache_v1:";
const prefetchedKeys = new Set<string>();
let mutationEpoch = 0;

function readSwrCache<T>(path: string): T | null {
  if (responseCache.has(path)) {
    return responseCache.get(path) as T;
  }
  try {
    const raw = sessionStorage.getItem(`${SESSION_CACHE_PREFIX}${path}`);
    if (raw) {
      const parsed = JSON.parse(raw) as T;
      responseCache.set(path, parsed);
      return parsed;
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

function writeSwrCache(path: string, value: unknown): void {
  if (
    !path.startsWith("/stocks") &&
    !path.startsWith("/market/overview") &&
    !path.startsWith("/sectors") &&
    !path.startsWith("/news")
  ) {
    return;
  }
  if (responseCache.size >= MAX_CACHE_ENTRIES) {
    const oldest = responseCache.keys().next().value;
    if (oldest !== undefined) responseCache.delete(oldest);
  }
  responseCache.set(path, value);
  try {
    const serialized = JSON.stringify(value);
    if (serialized.length <= 180_000) {
      sessionStorage.setItem(`${SESSION_CACHE_PREFIX}${path}`, serialized);
    }
  } catch {
    // ignore storage quota errors
  }
}

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

function invalidateGetCache(prefix?: string) {
  mutationEpoch += 1;
  if (!prefix) {
    inFlightGets.clear();
    return;
  }
  for (const key of Array.from(inFlightGets.keys())) {
    if (key.includes(`:${API_URL}${prefix}`)) {
      inFlightGets.delete(key);
    }
  }
}

async function performRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Content-Type", "application/json");
  const token = localStorage.getItem("psa_token");
  if (token) headers.set("Authorization", `Bearer ${token}`);

  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, { ...options, headers, cache: "no-store" });
  } catch {
    throw new ApiError("Cannot connect to the API. Start the backend and try again.", 0);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({})) as { detail?: string };
    throw new ApiError(body.detail ?? `Request failed (${response.status}).`, response.status);
  }
  return response.json() as Promise<T>;
}

function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const method = (options.method ?? "GET").toUpperCase();
  if (method !== "GET") {
    const baseResource = `/${path.split("?")[0].split("/")[1] ?? ""}`;
    invalidateGetCache(baseResource);
    return performRequest<T>(path, options).then((res) => {
      invalidateGetCache(baseResource);
      return res;
    });
  }

  const token = localStorage.getItem("psa_token") ?? "";
  const requestEpoch = mutationEpoch;
  const key = `${method}:${API_URL}${path}:${token}:${requestEpoch}`;
  const existing = inFlightGets.get(key);
  if (existing) return existing as Promise<T>;

  const pending = performRequest<T>(path, options).then((res) => {
    writeSwrCache(path, res);
    return res;
  });
  inFlightGets.set(key, pending);
  void pending.then(
    () => { if (inFlightGets.get(key) === pending) inFlightGets.delete(key); },
    () => { if (inFlightGets.get(key) === pending) inFlightGets.delete(key); },
  );
  return pending;
}

export const api = {
  health: () => request<HealthStatus>("/health"),
  overview: () => request<MarketOverview>("/market/overview"),
  quotes: (symbols: string[] = []) => {
    const clean = Array.from(new Set(symbols.map((s) => s.trim().toUpperCase()).filter(Boolean)));
    const qs = clean.length ? `?symbols=${encodeURIComponent(clean.join(","))}` : "";
    return request<BatchQuotesResponse>(`/quotes${qs}`);
  },
  stocks: (q = "", sector = "", limit = 1000) => {
    const params = new URLSearchParams();
    if (q) {
      params.set("q", q);
      params.set("query", q);
    }
    if (sector) params.set("sector", sector);
    if (limit) params.set("limit", String(limit));
    return request<{ items: Stock[]; data_source?: string; freshness_status?: string; last_updated?: string | null }>(`/stocks?${params.toString()}`);
  },
  stock: (symbol: string) => request<StockDetail>(`/stocks/${encodeURIComponent(symbol)}`),
  history: (symbol: string, range: string) =>
    request<HistoryResponse>(`/stocks/${encodeURIComponent(symbol)}/history?range=${range}`),
  dividends: (symbol: string) =>
    request<{
      items: Array<{ ex_date: string; amount: number; currency: string; source: string; inferred?: boolean }>;
      data_source?: string;
      freshness_status?: string;
      data_note?: string | null;
    }>(`/stocks/${encodeURIComponent(symbol)}/dividends`),
  indicators: (symbol: string) =>
    request<Record<string, unknown>>(`/stocks/${encodeURIComponent(symbol)}/indicators`),
  sectors: (period = "1D") => request<{
    items: Sector[];
    data_source: string;
    last_updated?: string;
    freshness_status?: string;
    cache_status?: string;
  }>(`/sectors?period=${period}`),
  sectorReturns: () => request<SectorReturnsResponse>("/sector-returns"),
  screener: (filters: URLSearchParams) =>
    request<ScreenerResponse>(`/screener?${filters.toString()}`),
  watchlist: () => request<{
    items: Stock[];
    unavailable_symbols?: string[];
    account: string;
    data_source: string;
    last_updated?: string;
    freshness_status?: string;
    cache_status?: string;
  }>("/watchlist"),
  addWatchlist: (symbol: string) =>
    request<{ message: string; symbol?: string; stock?: Stock }>("/watchlist", { method: "POST", body: JSON.stringify({ symbol }) }),
  toggleWatchlistFavorite: (symbol: string, is_favorite?: boolean) =>
    request<{ symbol: string; is_favorite: boolean; message: string }>(
      `/watchlist/${encodeURIComponent(symbol)}/favorite`,
      { method: "PATCH", body: JSON.stringify(is_favorite === undefined ? {} : { is_favorite }) },
    ),
  removeWatchlist: (symbol: string) =>
    request<{ message: string }>(`/watchlist/${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  portfolio: () => request<{
    items: Array<Stock & { shares: number; average_cost: number; invested: number; current_value: number }>;
    invested: number;
    current_value: number;
    return_pct: number;
    data_source?: string;
    freshness_status?: string;
    last_updated?: string | null;
  }>("/portfolio"),
  addHolding: (payload: { symbol: string; shares: number; average_cost: number }) =>
    request<{ message: string }>("/portfolio", { method: "POST", body: JSON.stringify(payload) }),
  removeHolding: (symbol: string) =>
    request<{ message: string }>(`/portfolio/${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  news: (symbol?: string) => {
    const params = new URLSearchParams();
    if (symbol) params.set("symbol", symbol);
    const query = params.toString();
    return request<{
      items: Array<{ id: number; headline: string; summary: string; published_at: string; source: string; url?: string | null }>;
      data_source?: string;
      freshness_status?: string;
      last_updated?: string | null;
    }>(`/news${query ? `?${query}` : ""}`);
  },
  chartConfig: () =>
    request<{ default_symbol: string; default_name: string; settings_version: number }>("/config/chart"),
  preferences: () => request<UserPreferencesPayload>("/preferences"),
  savePreferences: (payload: {
    currency?: string;
    email_alerts?: boolean;
    chart_settings?: string;
    favorite_sectors?: string[];
    favorite_stocks?: string[];
    sector_returns_settings?: Record<string, unknown>;
    app_settings?: Record<string, unknown>;
  }) =>
    request<UserPreferencesPayload>("/preferences", { method: "PUT", body: JSON.stringify(payload) }),
  favorites: () =>
    request<{ favorite_sectors: string[]; favorite_stocks: string[]; updated_at?: string | null }>("/favorites"),
  toggleFavoriteSector: (sector: string, is_favorite?: boolean) =>
    request<{ sector: string; is_favorite: boolean; favorite_sectors: string[]; message: string }>(
      "/favorites/sectors",
      { method: "PUT", body: JSON.stringify(is_favorite === undefined ? { sector } : { sector, is_favorite }) },
    ),
  toggleFavoriteStock: (symbol: string, is_favorite?: boolean) =>
    request<{ symbol: string; is_favorite: boolean; favorite_stocks: string[]; message: string }>(
      "/favorites/stocks",
      { method: "PUT", body: JSON.stringify(is_favorite === undefined ? { symbol } : { symbol, is_favorite }) },
    ),
  sectorReturnsSettings: () =>
    request<{ settings: { kingsOnly: boolean; topN: "3" | "5" | "all"; updatedAt?: number } }>("/sector-returns/settings"),
  saveSectorReturnsSettings: (payload: { kingsOnly?: boolean; topN?: "3" | "5" | "all"; updatedAt?: number }) =>
    request<{ settings: { kingsOnly: boolean; topN: "3" | "5" | "all"; updatedAt?: number }; message: string }>(
      "/sector-returns/settings",
      { method: "PUT", body: JSON.stringify(payload) },
    ),
  watchlistGroups: () => request<{ items: WatchlistGroup[] }>("/watchlist/groups"),
  createWatchlistGroup: (name: string, symbols: string[] = []) =>
    request<{ item: WatchlistGroup; message: string }>("/watchlist/groups", {
      method: "POST",
      body: JSON.stringify({ name, symbols }),
    }),
  updateWatchlistGroup: (id: number, payload: { name?: string; symbols?: string[] }) =>
    request<{ item: WatchlistGroup; message: string }>(`/watchlist/groups/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteWatchlistGroup: (id: number) =>
    request<{ message: string }>(`/watchlist/groups/${id}`, { method: "DELETE" }),
  addStockToWatchlistGroup: (groupId: number, symbol: string) =>
    request<{ item: WatchlistGroup; message: string }>(`/watchlist/groups/${groupId}/stocks`, {
      method: "POST",
      body: JSON.stringify({ symbol }),
    }),
  removeStockFromWatchlistGroup: (groupId: number, symbol: string) =>
    request<{ item: WatchlistGroup; message: string }>(`/watchlist/groups/${groupId}/stocks/${encodeURIComponent(symbol)}`, {
      method: "DELETE",
    }),
  alerts: () => request<{ items: PriceAlertItem[] }>("/alerts"),
  createAlert: (payload: { symbol: string; condition: "above" | "below"; target_price: number; note?: string }) =>
    request<{ item: PriceAlertItem; message: string }>("/alerts", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateAlert: (id: number, payload: { condition?: "above" | "below"; target_price?: number; note?: string; is_active?: boolean }) =>
    request<{ item: PriceAlertItem; message: string }>(`/alerts/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteAlert: (id: number) =>
    request<{ message: string }>(`/alerts/${id}`, { method: "DELETE" }),
  stockNote: (symbol: string) =>
    request<{ symbol: string; text: string; updated_at: string | null }>(`/stock-notes/${encodeURIComponent(symbol)}`),
  saveStockNote: (symbol: string, text: string) =>
    request<{ symbol: string; text: string; updated_at: string | null; message: string }>(
      `/stock-notes/${encodeURIComponent(symbol)}`,
      { method: "PUT", body: JSON.stringify({ text }) },
    ),
  exportUserData: () => request<Record<string, unknown>>("/user/export"),
  importUserData: (payload: Record<string, unknown>) =>
    request<{ message: string }>("/user/import", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  screenerSettings: () => request<{ settings: Record<string, unknown>; settings_version?: number; updated_at?: string | null }>("/screener/settings"),
  saveScreenerSettings: (payload: Record<string, unknown>) =>
    request<{ message: string; settings?: Record<string, unknown> }>("/screener/settings", { method: "PUT", body: JSON.stringify(payload) }),
  login: (payload: { email: string; password: string }) =>
    request<{ access_token: string; user: { id: number; email: string } }>("/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  register: (payload: { email: string; password: string }) =>
    request<{ access_token: string; user: { id: number; email: string } }>("/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getCachedStock: (symbol: string): StockDetail | null => {
    if (!symbol) return null;
    return readSwrCache<StockDetail>(`/stocks/${encodeURIComponent(symbol.toUpperCase())}`);
  },
  getCachedHistory: (symbol: string, range: string): HistoryResponse | null => {
    if (!symbol) return null;
    return readSwrCache<HistoryResponse>(
      `/stocks/${encodeURIComponent(symbol.toUpperCase())}/history?range=${range.toUpperCase()}`,
    );
  },
  getCachedIndicators: (symbol: string): Record<string, unknown> | null => {
    if (!symbol) return null;
    return readSwrCache<Record<string, unknown>>(`/stocks/${encodeURIComponent(symbol.toUpperCase())}/indicators`);
  },
  getCachedStockCatalog: (): Stock[] | null => {
    const res = readSwrCache<{ items: Stock[] }>("/stocks?limit=1000");
    return res?.items ?? null;
  },
  prefetchStock: (symbol: string, range = "1W"): void => {
    const sym = symbol.trim().toUpperCase();
    const rng = range.toUpperCase();
    if (!sym) return;
    const key = `${sym}:${rng}`;
    if (prefetchedKeys.has(key)) return;
    prefetchedKeys.add(key);
    void api.stock(sym).catch(() => {});
    if (!["5M", "15M"].includes(rng)) {
      void api.history(sym, rng).catch(() => {});
    }
  },
  preloadPopularStocks: async (symbols: string[], range = "1W"): Promise<void> => {
    const clean = Array.from(new Set(symbols.map((s) => s.trim().toUpperCase()).filter(Boolean)));
    const rng = range.toUpperCase();
    for (let i = 0; i < clean.length; i += 2) {
      const batch = clean.slice(i, i + 2);
      await Promise.allSettled(
        batch.flatMap((sym) => {
          const tasks: Promise<unknown>[] = [];
          if (!readSwrCache(`/stocks/${encodeURIComponent(sym)}`)) {
            tasks.push(api.stock(sym));
          }
          if (!readSwrCache(`/stocks/${encodeURIComponent(sym)}/history?range=${rng}`)) {
            tasks.push(api.history(sym, rng));
          }
          return tasks;
        }),
      );
    }
  },
};
