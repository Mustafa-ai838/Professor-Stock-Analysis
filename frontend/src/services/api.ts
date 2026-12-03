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
import { readLocalRecord, writeLocalRecord } from "./localPersistence";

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
const unauthorizedHandlers = new Set<() => void>();

export function registerUnauthorizedHandler(handler: () => void): () => void {
  unauthorizedHandlers.add(handler);
  return () => {
    unauthorizedHandlers.delete(handler);
  };
}

export function handleUnauthorizedToken(): void {
  try {
    localStorage.removeItem("psa_token");
    localStorage.removeItem("psa_email");
  } catch {
    // ignore storage errors
  }
  for (const fn of unauthorizedHandlers) {
    fn();
  }
}

export function clearApiSessionCaches(): void {
  mutationEpoch += 1;
  inFlightGets.clear();
  responseCache.clear();
  try {
    for (let i = sessionStorage.length - 1; i >= 0; i -= 1) {
      const k = sessionStorage.key(i);
      if (k && k.startsWith(SESSION_CACHE_PREFIX)) {
        sessionStorage.removeItem(k);
      }
    }
  } catch {
    // ignore storage errors
  }
}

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

function userDataCacheKey(path: string): string | null {
  const route = path.split("?")[0];
  if (
    route === "/watchlist" ||
    route === "/watchlist/groups" ||
    route === "/preferences" ||
    route === "/favorites" ||
    route === "/portfolio" ||
    route === "/alerts" ||
    route === "/screener/settings" ||
    route === "/sector-returns/settings" ||
    route.startsWith("/watchlist/groups/") ||
    route === "/favorites/sectors" ||
    route === "/favorites/stocks" ||
    route.startsWith("/watchlist/") ||
    route.startsWith("/portfolio/") ||
    route.startsWith("/alerts/") ||
    route.startsWith("/stock-notes/")
  ) {
    if (route.startsWith("/watchlist/groups")) return "api:/watchlist/groups";
    if (route.startsWith("/watchlist/")) return "api:/watchlist";
    if (route.startsWith("/favorites/")) return "api:/favorites";
    if (route.startsWith("/portfolio/")) return "api:/portfolio";
    if (route.startsWith("/alerts/")) return "api:/alerts";
    return `api:${route}`;
  }
  return null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function isWatchlistGroup(value: unknown): value is WatchlistGroup {
  return isRecord(value) &&
    typeof value.id === "number" &&
    typeof value.name === "string" &&
    typeof value.sort_order === "number" &&
    Array.isArray(value.symbols) &&
    value.symbols.every((symbol) => typeof symbol === "string") &&
    typeof value.created_at === "string";
}

function localGroupId(name: string): number {
  let hash = 5381;
  for (const character of name.toLowerCase()) hash = (hash * 33) ^ character.charCodeAt(0);
  return -Math.max(1, Math.abs(hash));
}

function canUseLocalMutationFallback(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 0 || error.status === 404 || error.status >= 500);
}

async function applyLocalGroupMutation(path: string, options: RequestInit): Promise<unknown> {
  const cacheKey = "api:/watchlist/groups";
  const cached = await readLocalRecord<unknown>(cacheKey);
  const groups = isRecord(cached) && Array.isArray(cached.items)
    ? cached.items.filter(isWatchlistGroup)
    : [];
  const route = path.split("?")[0];
  const payload = typeof options.body === "string" ? JSON.parse(options.body) as unknown : undefined;
  let nextGroups = [...groups];
  let item: WatchlistGroup | undefined;
  let message = "";

  if (route === "/watchlist/groups" && options.method === "POST") {
    if (!isRecord(payload) || typeof payload.name !== "string" || !payload.name.trim()) {
      throw new ApiError("A group name is required.", 422);
    }
    const name = payload.name.trim();
    if (groups.some((group) => group.name.toLowerCase() === name.toLowerCase())) {
      throw new ApiError(`Group '${name}' already exists on this device.`, 409);
    }
    const symbols = Array.isArray(payload.symbols)
      ? Array.from(new Set(payload.symbols.filter((symbol): symbol is string => typeof symbol === "string").map((symbol) => symbol.trim().toUpperCase()).filter(Boolean)))
      : [];
    item = {
      id: localGroupId(name),
      name,
      sort_order: groups.length,
      symbols,
      created_at: new Date().toISOString(),
    };
    nextGroups.push(item);
    message = `Group '${name}' is saved on this device only; the server did not confirm the save.`;
  } else {
    const id = Number(route.split("/")[3]);
    const groupIndex = nextGroups.findIndex((group) => group.id === id);
    if (groupIndex < 0) throw new ApiError("The group is not available in the local snapshot.", 404);
    const group = nextGroups[groupIndex];
    if (route === `/watchlist/groups/${id}` && options.method === "DELETE") {
      nextGroups = nextGroups.filter((_, index) => index !== groupIndex);
      message = `Group '${group.name}' was removed from this device only; server deletion was not confirmed.`;
    } else if (route === `/watchlist/groups/${id}` && options.method === "PATCH") {
      if (!isRecord(payload)) throw new ApiError("Invalid group update.", 422);
      const name = typeof payload.name === "string" ? payload.name.trim() : group.name;
      if (!name) throw new ApiError("A group name is required.", 422);
      if (nextGroups.some((other) => other.id !== id && other.name.toLowerCase() === name.toLowerCase())) {
        throw new ApiError(`Group '${name}' already exists on this device.`, 409);
      }
      const symbols = Array.isArray(payload.symbols)
        ? Array.from(new Set(payload.symbols.filter((symbol): symbol is string => typeof symbol === "string").map((symbol) => symbol.trim().toUpperCase()).filter(Boolean)))
        : group.symbols;
      item = { ...group, name, symbols };
      nextGroups[groupIndex] = item;
      message = `Group '${name}' was updated on this device only; the server did not confirm the save.`;
    } else if (route === `/watchlist/groups/${id}/stocks` && options.method === "POST") {
      if (!isRecord(payload) || typeof payload.symbol !== "string" || !payload.symbol.trim()) {
        throw new ApiError("A stock symbol is required.", 422);
      }
      const symbol = payload.symbol.trim().toUpperCase();
      item = { ...group, symbols: Array.from(new Set([...group.symbols, symbol])) };
      nextGroups[groupIndex] = item;
      message = `${symbol} was added to ${group.name} on this device only; the server did not confirm the save.`;
    } else if (route.startsWith(`/watchlist/groups/${id}/stocks/`) && options.method === "DELETE") {
      const symbol = decodeURIComponent(route.split("/").pop() ?? "").toUpperCase();
      item = { ...group, symbols: group.symbols.filter((entry) => entry.toUpperCase() !== symbol) };
      nextGroups[groupIndex] = item;
      message = `${symbol} was removed from ${group.name} on this device only; the server did not confirm the save.`;
    } else {
      throw new ApiError("This group operation is not available locally.", 404);
    }
  }

  const result = { items: nextGroups, local_only: true };
  await writeLocalRecord(cacheKey, result);
  return route === "/watchlist/groups" && options.method === "POST"
    ? { item, message, local_only: true }
    : options.method === "DELETE" && route === `/watchlist/groups/${Number(route.split("/")[3])}`
      ? { message, local_only: true }
      : { item, message, local_only: true };
}

function parseIsoMs(value: unknown): number {
  if (typeof value !== "string" || !value.trim()) return 0;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : 0;
}

function mergeLocalResponse(path: string, remoteValue: unknown, cachedValue: unknown): unknown {
  if (!isRecord(remoteValue) || !isRecord(cachedValue)) return remoteValue;
  const route = path.split("?")[0];
  const remote: Record<string, unknown> = { ...remoteValue, local_only: false };
  const remoteUpdatedMs = parseIsoMs(remote.updated_at);
  const cachedUpdatedMs = parseIsoMs(cachedValue.updated_at);
  const serverIsNewer = remoteUpdatedMs > 0 && cachedUpdatedMs > 0 && remoteUpdatedMs > cachedUpdatedMs;
  if (route === "/watchlist" && Array.isArray(remote.items) && Array.isArray(cachedValue.items)) {
    const items = new Map<string, Record<string, unknown>>();
    const remoteSymbols = new Set<string>();
    for (const item of cachedValue.items) {
      if (isRecord(item) && typeof item.symbol === "string") items.set(item.symbol.toUpperCase(), item);
    }
    for (const item of remote.items) {
      if (!isRecord(item) || typeof item.symbol !== "string") continue;
      const key = item.symbol.toUpperCase();
      remoteSymbols.add(key);
      const previous = items.get(key);
      items.set(key, {
        ...previous,
        ...item,
        is_favorite: Boolean(item.is_favorite) || Boolean(previous?.is_favorite),
      });
    }
    return { ...remote, items: Array.from(items.values()), local_only: Array.from(items.keys()).some((symbol) => !remoteSymbols.has(symbol)) };
  }
  if (route === "/watchlist/groups" && Array.isArray(remote.items) && Array.isArray(cachedValue.items)) {
    const groups = new Map<string, Record<string, unknown>>();
    const remoteNames = new Set<string>();
    let hasLocalMembers = false;
    for (const group of cachedValue.items) {
      if (isRecord(group) && typeof group.name === "string") groups.set(group.name.toLowerCase(), group);
    }
    for (const group of remote.items) {
      if (!isRecord(group) || typeof group.name !== "string") continue;
      const key = group.name.toLowerCase();
      remoteNames.add(key);
      const previous = groups.get(key);
      const symbols = new Set<string>();
      for (const value of [...(Array.isArray(previous?.symbols) ? previous.symbols : []), ...(Array.isArray(group.symbols) ? group.symbols : [])]) {
        if (typeof value === "string") symbols.add(value.toUpperCase());
      }
      if (Array.from(symbols).some((symbol) => !(Array.isArray(group.symbols) ? group.symbols : []).includes(symbol))) hasLocalMembers = true;
      groups.set(key, { ...previous, ...group, symbols: Array.from(symbols) });
    }
    const hasLocalGroups = Array.from(groups.keys()).some((name) => !remoteNames.has(name));
    const usedIds = new Set(
      Array.from(groups.entries())
        .filter(([name]) => remoteNames.has(name))
        .map(([, group]) => Number(group.id))
        .filter(Number.isFinite),
    );
    for (const [name, group] of groups) {
      if (!remoteNames.has(name)) {
        let id = localGroupId(String(group.name ?? name));
        while (usedIds.has(id)) id -= 1;
        group.id = id;
        usedIds.add(id);
      }
    }
    return { ...remote, items: Array.from(groups.values()), local_only: hasLocalGroups || hasLocalMembers };
  }
  if (
    (route === "/alerts" || route === "/portfolio") &&
    Array.isArray(remote.items) &&
    Array.isArray(cachedValue.items)
  ) {
    const itemKey = route === "/portfolio"
      ? (item: Record<string, unknown>) => String(item.symbol ?? "").toUpperCase()
      : (item: Record<string, unknown>) => `${String(item.symbol ?? "").toUpperCase()}:${String(item.condition ?? "")}:${String(item.target_price ?? "")}:${String(item.note ?? "")}`;
    const items = new Map<string, Record<string, unknown>>();
    const remoteKeys = new Set<string>();
    for (const item of cachedValue.items) {
      if (isRecord(item)) items.set(itemKey(item), item);
    }
    for (const item of remote.items) {
      if (isRecord(item)) {
        const key = itemKey(item);
        remoteKeys.add(key);
        items.set(key, { ...items.get(key), ...item });
      }
    }
    return { ...remote, items: Array.from(items.values()), local_only: Array.from(items.keys()).some((key) => !remoteKeys.has(key)) };
  }
  if (route === "/favorites") {
    const favoriteSectors = new Set<string>();
    const favoriteStocks = new Set<string>();
    for (const value of [
      ...(Array.isArray(cachedValue.favorite_sectors) ? cachedValue.favorite_sectors : []),
      ...(Array.isArray(remote.favorite_sectors) ? remote.favorite_sectors : []),
    ]) if (typeof value === "string") favoriteSectors.add(value);
    for (const value of [
      ...(Array.isArray(cachedValue.favorite_stocks) ? cachedValue.favorite_stocks : []),
      ...(Array.isArray(remote.favorite_stocks) ? remote.favorite_stocks : []),
    ]) if (typeof value === "string") favoriteStocks.add(value.toUpperCase());
    return {
      ...remote,
      favorite_sectors: Array.from(favoriteSectors),
      favorite_stocks: Array.from(favoriteStocks),
      local_only: favoriteSectors.size > (Array.isArray(remote.favorite_sectors) ? remote.favorite_sectors.length : 0) ||
        favoriteStocks.size > (Array.isArray(remote.favorite_stocks) ? remote.favorite_stocks.length : 0),
    };
  }
  if (route === "/preferences" || route === "/screener/settings" || route === "/sector-returns/settings") {
    if (serverIsNewer) return remote;
    const hasLocalValues = Object.keys(cachedValue).some((key) => key !== "updated_at" && key !== "local_only" && JSON.stringify(cachedValue[key]) !== JSON.stringify(remoteValue[key]));
    return { ...remote, ...cachedValue, updated_at: remote.updated_at ?? cachedValue.updated_at, storage_backend: remote.storage_backend, storage_persistent: remote.storage_persistent, local_only: hasLocalValues };
  }
  if (route.startsWith("/stock-notes/") && !serverIsNewer && !String(remote.text ?? "").trim() && String(cachedValue.text ?? "").trim()) {
    return { ...remote, ...cachedValue, updated_at: remote.updated_at ?? cachedValue.updated_at, local_only: true };
  }
  return remote;
}

async function updateLocalCacheAfterMutation(path: string, options: RequestInit, result: unknown): Promise<void> {
  const route = path.split("?")[0];
  const cacheKey = userDataCacheKey(route);
  if (!cacheKey) return;
  const existing = await readLocalRecord<unknown>(cacheKey);
  const defaults: Record<string, unknown> = {
    "api:/watchlist": { items: [] },
    "api:/watchlist/groups": { items: [] },
    "api:/favorites": { favorite_sectors: [], favorite_stocks: [] },
    "api:/alerts": { items: [] },
    "api:/portfolio": { items: [] },
    "api:/preferences": {},
    "api:/screener/settings": { settings: {} },
    "api:/sector-returns/settings": { settings: {} },
  };
  const initial = isRecord(existing) ? existing : defaults[cacheKey];
  if (!isRecord(initial)) return;
  const payload = typeof options.body === "string" ? JSON.parse(options.body) as unknown : undefined;
  let next: Record<string, unknown> = { ...initial };
  const response = isRecord(result) ? result : {};

  if (route === "/watchlist" && options.method === "POST") {
    const stock = isRecord(response.stock) ? response.stock : undefined;
    if (stock && Array.isArray(next.items)) {
      next.items = [...next.items.filter((item) => !isRecord(item) || item.symbol !== stock.symbol), stock];
    }
  } else if (route.startsWith("/watchlist/") && route.endsWith("/favorite") && Array.isArray(next.items)) {
    const symbol = decodeURIComponent(route.split("/")[2] ?? "").toUpperCase();
    next.items = next.items.map((item) => isRecord(item) && String(item.symbol).toUpperCase() === symbol
      ? { ...item, is_favorite: response.is_favorite }
      : item);
  } else if (/^\/watchlist\/[^/]+$/.test(route) && options.method === "DELETE" && Array.isArray(next.items)) {
    const symbol = decodeURIComponent(route.split("/")[2] ?? "").toUpperCase();
    next.items = next.items.filter((item) => !isRecord(item) || String(item.symbol).toUpperCase() !== symbol);
  } else if (route === "/watchlist/groups" && options.method === "POST" && isRecord(response.item) && Array.isArray(next.items)) {
    const item = response.item;
    next.items = [...next.items.filter((group) => !isRecord(group) || String(group.name).toLowerCase() !== String(item.name).toLowerCase()), item];
  } else if (route.startsWith("/watchlist/groups/") && Array.isArray(next.items)) {
    const item = isRecord(response.item) ? response.item : undefined;
    const id = Number(route.split("/")[3]);
    if (options.method === "DELETE" && !route.includes("/stocks/")) {
      next.items = next.items.filter((group) => !isRecord(group) || Number(group.id) !== id);
    } else if (item) {
      next.items = [...next.items.filter((group) => !isRecord(group) || Number(group.id) !== id), item];
    }
  } else if (route === "/preferences" && isRecord(payload)) {
    next = { ...next, ...payload };
  } else if ((route === "/favorites" || route.startsWith("/favorites/")) && isRecord(response)) {
    next = { ...next, ...response };
  } else if (route === "/alerts" && options.method === "POST" && Array.isArray(next.items)) {
    const item = isRecord(response.item) ? response.item : undefined;
    if (item) next.items = [item, ...next.items.filter((existingItem) => !isRecord(existingItem) || Number(existingItem.id) !== Number(item.id))];
  } else if (route.startsWith("/alerts/") && Array.isArray(next.items)) {
    const id = Number(route.split("/")[2]);
    if (options.method === "DELETE") next.items = next.items.filter((item) => !isRecord(item) || Number(item.id) !== id);
    else if (isRecord(response.item)) next.items = next.items.map((item) => isRecord(item) && Number(item.id) === id ? response.item : item);
  } else if (route === "/portfolio" && options.method === "POST" && isRecord(payload) && Array.isArray(next.items)) {
    const symbol = String(payload.symbol ?? "").trim().toUpperCase();
    const shares = Number(payload.shares);
    const averageCost = Number(payload.average_cost);
    if (symbol && Number.isFinite(shares) && Number.isFinite(averageCost)) {
      const rest = next.items.filter((item) => !isRecord(item) || String(item.symbol ?? "").toUpperCase() !== symbol);
      const existingItem = next.items.find((item) => isRecord(item) && String(item.symbol ?? "").toUpperCase() === symbol);
      const base = isRecord(existingItem) ? existingItem : { symbol, name: symbol, sector: "", price: averageCost, change_pct: 0, volume: null, market_cap: null, dividend_yield: null, data_source: "" };
      next.items = [...rest, { ...base, shares, average_cost: averageCost, invested: shares * averageCost, current_value: shares * Number(base.price ?? averageCost) }];
    }
  } else if (route.startsWith("/portfolio/") && options.method === "DELETE" && Array.isArray(next.items)) {
    const symbol = decodeURIComponent(route.split("/")[2] ?? "").toUpperCase();
    next.items = next.items.filter((item) => !isRecord(item) || String(item.symbol).toUpperCase() !== symbol);
  } else if (route === "/sector-returns/settings" && isRecord(response.settings)) {
    next = { ...next, settings: response.settings, updated_at: new Date().toISOString() };
  } else if (route === "/screener/settings" && isRecord(payload)) {
    const settings = isRecord(next.settings) ? next.settings : {};
    next.settings = { ...settings, ...payload };
    next.updated_at = new Date().toISOString();
  } else if (route.startsWith("/stock-notes/") && isRecord(response)) {
    next = { ...next, ...response };
  }
  await writeLocalRecord(cacheKey, next);
}

async function cacheUserData(path: string, value: unknown): Promise<unknown> {
  const key = userDataCacheKey(path);
  if (!key) return value;
  try {
    const cached = await readLocalRecord<unknown>(key);
    const merged = cached === undefined ? value : mergeLocalResponse(path, value, cached);
    await writeLocalRecord(key, merged);
    return merged;
  } catch (error) {
    console.error("Could not persist a local data snapshot.", error);
    return value;
  }
}

async function readCachedUserData(path: string, cause: unknown): Promise<unknown> {
  const key = userDataCacheKey(path);
  if (!key || (cause instanceof ApiError && cause.status !== 0 && cause.status < 500)) throw cause;
  try {
    const cached = await readLocalRecord<unknown>(key);
    if (cached !== undefined) return { ...(isRecord(cached) ? cached : {}), local_only: true };
  } catch (error) {
    console.error("Could not read the local data snapshot.", error);
  }
  throw cause;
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
    if (response.status === 401 && token && !path.startsWith("/auth/")) {
      handleUnauthorizedToken();
    }
    throw new ApiError(body.detail ?? `Request failed (${response.status}).`, response.status);
  }
  return response.json() as Promise<T>;
}

function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const method = (options.method ?? "GET").toUpperCase();
  if (method !== "GET") {
    const baseResource = `/${path.split("?")[0].split("/")[1] ?? ""}`;
    invalidateGetCache(baseResource);
    return performRequest<T>(path, options)
      .then(async (res) => {
        try {
          await updateLocalCacheAfterMutation(path, { ...options, method }, res);
        } catch (error) {
          console.error("The server saved the change, but its local backup could not be updated.", error);
        }
        invalidateGetCache(baseResource);
        return res;
      })
      .catch(async (cause: unknown) => {
        if (!path.split("?")[0].startsWith("/watchlist/groups") || !canUseLocalMutationFallback(cause)) throw cause;
        const result = await applyLocalGroupMutation(path, { ...options, method });
        invalidateGetCache(baseResource);
        return result as T;
      });
  }

  const token = localStorage.getItem("psa_token") ?? "";
  const requestEpoch = mutationEpoch;
  const key = `${method}:${API_URL}${path}:${token}:${requestEpoch}`;
  const existing = inFlightGets.get(key);
  if (existing) return existing as Promise<T>;

  const pending = performRequest<T>(path, options)
    .then(async (res) => {
      const cachedResponse = await cacheUserData(path, res);
      writeSwrCache(path, cachedResponse);
      return cachedResponse as T;
    })
    .catch((cause: unknown) => readCachedUserData(path, cause) as Promise<T>);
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
    local_only?: boolean;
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
  watchlistGroups: () => request<{ items: WatchlistGroup[]; local_only?: boolean }>("/watchlist/groups"),
  createWatchlistGroup: (name: string, symbols: string[] = []) =>
    request<{ item: WatchlistGroup; message: string; local_only?: boolean }>("/watchlist/groups", {
      method: "POST",
      body: JSON.stringify({ name, symbols }),
    }),
  updateWatchlistGroup: (id: number, payload: { name?: string; symbols?: string[] }) =>
    request<{ item: WatchlistGroup; message: string; local_only?: boolean }>(`/watchlist/groups/${id}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  deleteWatchlistGroup: (id: number) =>
    request<{ message: string; local_only?: boolean }>(`/watchlist/groups/${id}`, { method: "DELETE" }),
  addStockToWatchlistGroup: (groupId: number, symbol: string) =>
    request<{ item: WatchlistGroup; message: string; local_only?: boolean }>(`/watchlist/groups/${groupId}/stocks`, {
      method: "POST",
      body: JSON.stringify({ symbol }),
    }),
  removeStockFromWatchlistGroup: (groupId: number, symbol: string) =>
    request<{ item: WatchlistGroup; message: string; local_only?: boolean }>(`/watchlist/groups/${groupId}/stocks/${encodeURIComponent(symbol)}`, {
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
  screenerSettings: () => request<{ settings: Record<string, unknown>; settings_version?: number; updated_at?: string | null; local_only?: boolean }>("/screener/settings"),
  saveScreenerSettings: (payload: Record<string, unknown>) =>
    request<{ message: string; settings?: Record<string, unknown> }>("/screener/settings", { method: "PUT", body: JSON.stringify(payload) }),
  me: () =>
    request<{
      id: number;
      email: string;
      is_demo: boolean;
      authenticated?: boolean;
      storage_backend?: string;
      storage_persistent?: boolean;
    }>("/auth/me"),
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
