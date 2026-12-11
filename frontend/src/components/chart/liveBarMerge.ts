import { isKse100Symbol } from "../../config/chartConfig";
import type { PricePoint } from "../../types";

export interface LiveQuoteLike {
  symbol?: string;
  price?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  volume?: number | null;
  last_traded?: string | null;
  updated_at?: string | null;
  freshness_status?: string | null;
  no_data?: boolean;
}

export interface PeriodVolumeBaseline {
  key: string;
  historyLastDate: string;
  lastSessionVolume?: number | null;
  priorPeriodVolume: number;
  priorComputed: boolean;
}

const AGGREGATED_TFS = new Set(["1W", "1M", "3M", "1Y"]);
const INTRADAY_TFS = new Set(["5M", "15M", "1H", "4H"]);

function parseYmdUtc(dateStr: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(dateStr.trim());
  if (!m) return null;
  const y = Number(m[1]);
  const mo = Number(m[2]) - 1;
  const d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo || dt.getUTCDate() !== d) return null;
  return dt;
}

export function isoWeekKey(dateStr: string): string | null {
  const dt = parseYmdUtc(dateStr);
  if (!dt) return null;
  const target = new Date(dt.getTime());
  const dayNum = dt.getUTCDay() || 7;
  target.setUTCDate(target.getUTCDate() + 4 - dayNum);
  const isoYear = target.getUTCFullYear();
  const yearStart = new Date(Date.UTC(isoYear, 0, 1));
  const isoWeek = Math.ceil(((target.getTime() - yearStart.getTime()) / 86400000 + 1) / 7);
  return `${isoYear}-W${String(isoWeek).padStart(2, "0")}`;
}

export function getPeriodKey(dateStr: string, timeframe: string): string | null {
  const ymd = dateStr.trim().slice(0, 10);
  const dt = parseYmdUtc(ymd);
  if (!dt) return null;
  const tf = timeframe.toUpperCase();
  if (tf === "1W") return isoWeekKey(ymd);
  if (tf === "1M") return ymd.slice(0, 7);
  if (tf === "3M") {
    const q = Math.floor(dt.getUTCMonth() / 3) + 1;
    return `${dt.getUTCFullYear()}-Q${q}`;
  }
  if (tf === "1Y") return ymd.slice(0, 4);
  return ymd;
}

export function createPeriodBaseline(
  symbol: string,
  timeframe: string,
  items: PricePoint[],
  lastSession?: string | null,
  lastSessionVolume?: number | null,
): PeriodVolumeBaseline | null {
  if (!items.length) return null;
  const tf = timeframe.toUpperCase();
  const last = items[items.length - 1];
  const periodKey = getPeriodKey(last.timestamp, tf);
  if (!periodKey) return null;
  const historyLastDate = (lastSession || last.timestamp).slice(0, 10);
  const cleanSessionVol =
    typeof lastSessionVolume === "number" && Number.isFinite(lastSessionVolume) && lastSessionVolume >= 0
      ? lastSessionVolume
      : null;
  return {
    key: `${symbol.toUpperCase()}:${tf}:${periodKey}`,
    historyLastDate,
    lastSessionVolume: cleanSessionVol,
    priorPeriodVolume: tf === "1D" ? 0 : Math.max(0, Number(last.volume) || 0),
    priorComputed: tf === "1D",
  };
}

export function mergeQuoteIntoBars(
  prevBars: PricePoint[],
  quote: LiveQuoteLike | null | undefined,
  symbol: string,
  timeframe: string,
  baseline: PeriodVolumeBaseline | null,
): PricePoint[] {
  if (!prevBars.length || !quote) return prevBars;
  if (quote.no_data || quote.freshness_status === "UNAVAILABLE") return prevBars;
  if (quote.symbol && quote.symbol.toUpperCase() !== symbol.toUpperCase()) return prevBars;

  const qPrice = typeof quote.price === "number" && Number.isFinite(quote.price) && quote.price > 0
    ? quote.price
    : null;
  if (qPrice === null) return prevBars;

  const tf = timeframe.toUpperCase();
  const last = prevBars[prevBars.length - 1];
  const isIndex = isKse100Symbol(symbol);
  const qDateRaw = (quote.last_traded || quote.updated_at || "").slice(0, 10);
  const qDateValid = parseYmdUtc(qDateRaw) ? qDateRaw : "";

  if (INTRADAY_TFS.has(tf)) {
    const lastDay = last.timestamp.slice(0, 10);
    if (!qDateValid || qDateValid !== lastDay) return prevBars;
    const nextClose = qPrice;
    const nextHigh = Math.max(last.high, nextClose);
    const nextLow = Math.min(last.low, nextClose);
    if (nextClose === last.close && nextHigh === last.high && nextLow === last.low) {
      return prevBars;
    }
    const nextBars = prevBars.slice();
    nextBars[nextBars.length - 1] = {
      ...last,
      high: nextHigh,
      low: nextLow,
      close: nextClose,
    };
    return nextBars;
  }

  if (!qDateValid) return prevBars;

  const lastPeriodKey = getPeriodKey(last.timestamp, tf);
  const qPeriodKey = getPeriodKey(qDateValid, tf);
  if (!lastPeriodKey || !qPeriodKey) return prevBars;

  // Never regress older periods behind the latest chart bar
  if (qPeriodKey < lastPeriodKey) return prevBars;

  const qVol = typeof quote.volume === "number" && Number.isFinite(quote.volume) && quote.volume >= 0
    ? quote.volume
    : null;
  const qOpen = !isIndex && typeof quote.open === "number" && Number.isFinite(quote.open) && quote.open > 0
    ? quote.open
    : qPrice;
  const qHigh = !isIndex && typeof quote.high === "number" && Number.isFinite(quote.high) && quote.high > 0
    ? Math.max(quote.high, qPrice)
    : qPrice;
  const qLow = !isIndex && typeof quote.low === "number" && Number.isFinite(quote.low) && quote.low > 0
    ? Math.min(quote.low, qPrice)
    : qPrice;

  const expectedBaselineKey = `${symbol.toUpperCase()}:${tf}:${lastPeriodKey}`;

  if (qPeriodKey === lastPeriodKey) {
    let nextVolume = last.volume ?? 0;
    if (!isIndex && qVol !== null) {
      if (tf === "1D") {
        nextVolume = Math.max(last.volume ?? 0, qVol);
      } else if (AGGREGATED_TFS.has(tf)) {
        if (baseline && baseline.key === expectedBaselineKey) {
          if (!baseline.priorComputed) {
            if (qDateValid > baseline.historyLastDate) {
              baseline.priorPeriodVolume = Math.max(0, last.volume ?? 0);
            } else if (baseline.lastSessionVolume !== undefined && baseline.lastSessionVolume !== null) {
              baseline.priorPeriodVolume = Math.max(0, (last.volume ?? 0) - baseline.lastSessionVolume);
            } else {
              baseline.priorPeriodVolume = Math.max(0, (last.volume ?? 0) - qVol);
            }
            baseline.priorComputed = true;
          }
          nextVolume = Math.max(last.volume ?? 0, baseline.priorPeriodVolume + qVol);
        } else {
          nextVolume = Math.max(last.volume ?? 0, qVol);
        }
      }
    }

    const nextOpen = isIndex && tf === "1D"
      ? qPrice
      : tf === "1D" && (!last.open || last.open <= 0)
      ? qOpen
      : last.open;
    const nextHigh = isIndex && tf === "1D" ? qPrice : Math.max(last.high, qHigh);
    const nextLow = isIndex && tf === "1D" ? qPrice : Math.min(last.low, qLow);
    const nextClose = qPrice;

    if (
      nextOpen === last.open &&
      nextHigh === last.high &&
      nextLow === last.low &&
      nextClose === last.close &&
      nextVolume === last.volume
    ) {
      return prevBars;
    }

    const nextBars = prevBars.slice();
    nextBars[nextBars.length - 1] = {
      ...last,
      open: nextOpen,
      high: nextHigh,
      low: nextLow,
      close: nextClose,
      volume: isIndex ? 0 : nextVolume,
    };
    return nextBars;
  }

  // New period started (e.g., new session day on 1D or new ISO week on 1W)
  const newBar: PricePoint = {
    timestamp: `${qDateValid}T00:00:00+00:00`,
    open: isIndex ? qPrice : qOpen,
    high: isIndex ? qPrice : qHigh,
    low: isIndex ? qPrice : qLow,
    close: qPrice,
    volume: isIndex ? 0 : (qVol ?? 0),
  };
  if (baseline) {
    baseline.key = `${symbol.toUpperCase()}:${tf}:${qPeriodKey}`;
    baseline.historyLastDate = qDateValid;
    baseline.priorPeriodVolume = 0;
    baseline.priorComputed = true;
  }
  return [...prevBars, newBar];
}
