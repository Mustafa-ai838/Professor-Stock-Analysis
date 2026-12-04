import { useEffect, useRef, useState } from "react";
import { api } from "../services/api";
import type { BatchQuoteItem, HealthStatus, MarketHoursConfig, Stock } from "../types";

const fallbackPollSeconds = Number(import.meta.env.VITE_FRONTEND_POLL_INTERVAL ?? "60");
const DEFAULT_POLL_SECONDS =
  Number.isFinite(fallbackPollSeconds) && fallbackPollSeconds >= 1 ? fallbackPollSeconds : 60;

const DEFAULT_HOURS: MarketHoursConfig = {
  timezone: "Asia/Karachi",
  open: "09:30",
  close: "15:30",
  friday_close: "16:30",
  friday_break_start: "12:00",
  friday_break_end: "14:30",
  trading_days: [0, 1, 2, 3, 4],
};

export interface MarketScheduleState {
  loaded: boolean;
  apiOnline: boolean | null;
  pollIntervalSeconds: number;
  marketIsOpen: boolean;
  marketStatus: string;
  dataStatus: string;
  dataSourceUnavailable: boolean;
  marketHours: MarketHoursConfig;
  lastUpdated: string | null;
  lastPriceUpdate?: string | null;
  lastDailyUpdate?: string | null;
}

let sharedSchedule: MarketScheduleState = {
  loaded: false,
  apiOnline: null,
  pollIntervalSeconds: DEFAULT_POLL_SECONDS,
  marketIsOpen: computeMarketOpenFromHours(DEFAULT_HOURS),
  marketStatus: computeMarketOpenFromHours(DEFAULT_HOURS) ? "MARKET OPEN" : "MARKET CLOSED",
  dataStatus: "DATA UNAVAILABLE",
  dataSourceUnavailable: false,
  marketHours: DEFAULT_HOURS,
  lastUpdated: null,
  lastPriceUpdate: null,
  lastDailyUpdate: null,
};

const listeners = new Set<(next: MarketScheduleState) => void>();
let inFlightHealth: Promise<MarketScheduleState> | null = null;

function toMinutes(hhmm: string): number {
  const [hStr, mStr] = hhmm.split(":");
  const h = Number(hStr);
  const m = Number(mStr);
  return (Number.isFinite(h) ? h : 0) * 60 + (Number.isFinite(m) ? m : 0);
}

export function computeMarketOpenFromHours(hours: MarketHoursConfig = DEFAULT_HOURS, date = new Date()): boolean {
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: hours.timezone || "Asia/Karachi",
      weekday: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).formatToParts(date);

    const weekdayMap: Record<string, number> = {
      Mon: 0,
      Tue: 1,
      Wed: 2,
      Thu: 3,
      Fri: 4,
      Sat: 5,
      Sun: 6,
    };
    const wdPart = parts.find((p) => p.type === "weekday")?.value ?? "";
    const weekday = weekdayMap[wdPart];
    const tradingDays = hours.trading_days?.length ? hours.trading_days : [0, 1, 2, 3, 4];
    if (weekday === undefined || !tradingDays.includes(weekday)) {
      return false;
    }

    const hour = Number(parts.find((p) => p.type === "hour")?.value ?? "0") % 24;
    const minute = Number(parts.find((p) => p.type === "minute")?.value ?? "0");
    const mins = hour * 60 + minute;
    const closeHhmm = weekday === 4 ? (hours.friday_close || "16:30") : hours.close;
    if (mins < toMinutes(hours.open) || mins > toMinutes(closeHhmm)) {
      return false;
    }
    if (weekday === 4) {
      const breakStart = toMinutes(hours.friday_break_start || "12:00");
      const breakEnd = toMinutes(hours.friday_break_end || "14:30");
      if (breakEnd > breakStart && mins > breakStart && mins < breakEnd) {
        return false;
      }
    }
    return true;
  } catch {
    return false;
  }
}

function marketHoursKey(hours: MarketHoursConfig): string {
  return `${hours.timezone}|${hours.open}|${hours.close}|${hours.friday_close || "16:30"}|${hours.friday_break_start || "12:00"}|${hours.friday_break_end || "14:30"}|${(hours.trading_days || []).join(",")}`;
}

function scheduleEquals(a: MarketScheduleState, b: MarketScheduleState): boolean {
  return (
    a.loaded === b.loaded &&
    a.apiOnline === b.apiOnline &&
    a.pollIntervalSeconds === b.pollIntervalSeconds &&
    a.marketIsOpen === b.marketIsOpen &&
    a.marketStatus === b.marketStatus &&
    a.dataStatus === b.dataStatus &&
    a.dataSourceUnavailable === b.dataSourceUnavailable &&
    marketHoursKey(a.marketHours) === marketHoursKey(b.marketHours)
  );
}

function applyHealth(health: HealthStatus): MarketScheduleState {
  const incomingHours = health.market_hours;
  const hours =
    incomingHours && marketHoursKey(incomingHours) !== marketHoursKey(sharedSchedule.marketHours)
      ? incomingHours
      : sharedSchedule.marketHours;
  const interval =
    typeof health.frontend_poll_interval_seconds === "number" &&
    health.frontend_poll_interval_seconds >= 1
      ? health.frontend_poll_interval_seconds
      : DEFAULT_POLL_SECONDS;
  const marketIsOpen =
    typeof health.market_is_open === "boolean"
      ? health.market_is_open
      : health.market_status
      ? health.market_status === "MARKET OPEN"
      : computeMarketOpenFromHours(hours);
  const rawData =
    health.market_data_status ?? (health.data_source === "DEMO" ? "DEMO DATA" : "DATA UNAVAILABLE");
  const dataSourceUnavailable =
    Boolean(health.data_source_unavailable) ||
    rawData === "DATA UNAVAILABLE" ||
    health.data_source_health?.status === "unavailable";
  const displayLabel = dataSourceUnavailable
    ? "DATA UNAVAILABLE"
    : rawData === "DELAYED"
    ? "LIVE (PSX)"
    : rawData;
  return {
    loaded: true,
    apiOnline: true,
    pollIntervalSeconds: interval,
    marketIsOpen,
    marketStatus: health.market_status ?? (marketIsOpen ? "MARKET OPEN" : "MARKET CLOSED"),
    dataStatus: displayLabel,
    dataSourceUnavailable,
    marketHours: hours,
    lastUpdated: health.last_updated,
    lastPriceUpdate: health.last_price_update ?? health.last_updated,
    lastDailyUpdate: health.last_daily_update ?? health.last_daily_as_of ?? null,
  };
}

function broadcast(next: MarketScheduleState) {
  const changed = !scheduleEquals(sharedSchedule, next);
  sharedSchedule = changed
    ? next
    : { ...sharedSchedule, lastUpdated: next.lastUpdated };
  if (!changed) return;
  for (const fn of listeners) fn(next);
}

export async function refreshMarketSchedule(force = false): Promise<MarketScheduleState> {
  if (!force && inFlightHealth) return inFlightHealth;
  const p = api
    .health()
    .then((health) => {
      const next = applyHealth(health);
      broadcast(next);
      return next;
    })
    .catch(() => {
      const hours = sharedSchedule.marketHours;
      const openNow = computeMarketOpenFromHours(hours);
      const next: MarketScheduleState = {
        ...sharedSchedule,
        loaded: true,
        apiOnline: false,
        marketIsOpen: openNow,
        marketStatus: openNow ? "MARKET OPEN" : "MARKET CLOSED",
      };
      broadcast(next);
      return next;
    })
    .finally(() => {
      if (inFlightHealth === p) inFlightHealth = null;
    });
  inFlightHealth = p;
  return p;
}

export function useMarketSchedule(): MarketScheduleState {
  const [schedule, setSchedule] = useState<MarketScheduleState>(sharedSchedule);

  useEffect(() => {
    listeners.add(setSchedule);
    if (!sharedSchedule.loaded) {
      void refreshMarketSchedule();
    } else {
      setSchedule(sharedSchedule);
    }
    return () => {
      listeners.delete(setSchedule);
    };
  }, []);

  return schedule;
}

export function formatTimeHHMM(value?: string | Date | null, timeZone = "Asia/Karachi"): string {
  try {
    const date = value instanceof Date ? value : value ? new Date(value) : new Date();
    if (Number.isNaN(date.getTime())) return "--:--";
    return new Intl.DateTimeFormat("en-GB", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      timeZone,
    }).format(date);
  } catch {
    return "--:--";
  }
}

export function hasNoQuoteData(
  stock?: { no_data?: boolean; freshness_status?: string; price?: number | null } | null,
): boolean {
  return Boolean(
    !stock ||
      stock.no_data ||
      stock.freshness_status === "UNAVAILABLE" ||
      stock.price == null ||
      !Number.isFinite(stock.price) ||
      stock.price <= 0,
  );
}

/** Merge batched quote updates into an existing list without reordering or removing items. */
export function mergeStockQuotes<T extends Stock>(
  prev: T[],
  quotesBySymbol: Map<string, BatchQuoteItem>,
  missingSymbols?: Set<string>,
  markUnreturnedAsNoData = false,
): T[] {
  let anyChanged = false;
  const next = prev.map((item) => {
    const sym = item.symbol.toUpperCase();
    const q = quotesBySymbol.get(sym);
    const isUnavailable =
      Boolean(missingSymbols?.has(sym)) ||
      (markUnreturnedAsNoData && !q) ||
      q?.freshness_status === "UNAVAILABLE" ||
      (q != null && (!Number.isFinite(q.price) || q.price <= 0));

    if (isUnavailable) {
      if (item.no_data && item.freshness_status === "UNAVAILABLE") return item;
      anyChanged = true;
      return {
        ...item,
        no_data: true,
        freshness_status: "UNAVAILABLE" as const,
      };
    }

    if (!q) return item;
    const samePrice = item.price === q.price;
    const sameChg = item.change === (q.change ?? item.change);
    const samePct = item.change_pct === q.change_pct;
    const sameVol = item.volume === (q.volume ?? item.volume);
    const sameUpdated = item.updated_at === (q.updated_at ?? item.updated_at);
    const sameFreshness = item.freshness_status === (q.freshness_status ?? item.freshness_status);
    const sameNoData = !item.no_data;
    if (samePrice && sameChg && samePct && sameVol && sameUpdated && sameFreshness && sameNoData) {
      return item;
    }
    anyChanged = true;
    return {
      ...item,
      price: q.price,
      change: q.change !== undefined ? q.change : item.change,
      change_pct: q.change_pct,
      volume: q.volume !== undefined ? q.volume : item.volume,
      updated_at: q.updated_at ?? item.updated_at,
      last_traded: q.last_traded ?? item.last_traded,
      freshness_status: q.freshness_status ?? item.freshness_status,
      data_source: q.data_source ?? item.data_source,
      no_data: false,
    };
  });
  return anyChanged ? next : prev;
}

export function usePolling(callback: () => Promise<void>, enabled = true) {
  const schedule = useMarketSchedule();
  const lastRanCallbackRef = useRef<(() => Promise<void>) | null>(null);
  const prevMarketOpenRef = useRef<boolean>(schedule.marketIsOpen);
  const hoursKey = marketHoursKey(schedule.marketHours);

  useEffect(() => {
    if (!enabled) {
      lastRanCallbackRef.current = null;
      return;
    }
    let active = true;
    let inFlight = false;

    async function refresh(force = false) {
      if (!active || (!force && document.hidden) || inFlight) return;
      inFlight = true;
      try {
        await callback();
      } catch (error) {
        console.error("Market data refresh failed.", error);
      } finally {
        inFlight = false;
      }
    }

    const onVisibilityChange = () => {
      if (!document.hidden && schedule.marketIsOpen) {
        void refresh(true);
      }
    };

    const callbackChanged = lastRanCallbackRef.current !== callback;
    const marketJustOpened = !prevMarketOpenRef.current && schedule.marketIsOpen;
    prevMarketOpenRef.current = schedule.marketIsOpen;
    if (callbackChanged || marketJustOpened) {
      lastRanCallbackRef.current = callback;
      void refresh(true);
    }

    // Refresh on configured interval (1 minute default) ONLY while market is open;
    // while closed, check local PKT clock once per minute (zero network calls) so open tabs auto-start at 09:30 PKT
    let timer: number | undefined;
    if (schedule.loaded && schedule.marketIsOpen) {
      timer = window.setInterval(() => {
        if (!computeMarketOpenFromHours(schedule.marketHours)) {
          void refreshMarketSchedule(true);
          return;
        }
        void refresh();
      }, schedule.pollIntervalSeconds * 1000);
    } else if (schedule.loaded && !schedule.marketIsOpen) {
      timer = window.setInterval(() => {
        if (computeMarketOpenFromHours(schedule.marketHours)) {
          void refreshMarketSchedule(true);
        }
      }, 60_000);
    }

    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      active = false;
      if (timer !== undefined) window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [
    callback,
    enabled,
    schedule.loaded,
    schedule.marketIsOpen,
    schedule.pollIntervalSeconds,
    hoursKey,
  ]);
}
