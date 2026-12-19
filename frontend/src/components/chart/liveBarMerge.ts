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
  lastIntradayDay?: string;
  priorDayBucketsVolume?: number;
}

const AGGREGATED_TFS = new Set(["1W", "1M", "3M", "1Y"]);
const INTRADAY_TFS = new Set(["5M", "15M", "1H", "4H"]);

function getPktParts(input: string | Date): {
  ymd: string;
  weekday: number;
  mins: number;
  year: number;
  month: number;
  day: number;
} | null {
  const d = input instanceof Date ? input : new Date(input);
  if (Number.isNaN(d.getTime())) return null;
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Karachi",
    weekday: "short",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(d);
  const wdMap: Record<string, number> = { Mon: 0, Tue: 1, Wed: 2, Thu: 3, Fri: 4, Sat: 5, Sun: 6 };
  const val = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  const wd = wdMap[val("weekday")];
  const year = Number(val("year"));
  const month = Number(val("month"));
  const day = Number(val("day"));
  const hour = Number(val("hour")) % 24;
  const minute = Number(val("minute"));
  if (wd === undefined || !Number.isFinite(year) || !Number.isFinite(month) || !Number.isFinite(day)) {
    return null;
  }
  const ymd = `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
  return { ymd, weekday: wd, mins: hour * 60 + minute, year, month, day };
}

export function getPsxIntradayBucketUtcIso(input: string | Date, timeframe: string): string | null {
  const tf = timeframe.toUpperCase();
  if (tf !== "1H" && tf !== "4H") return null;
  const pkt = getPktParts(input);
  if (!pkt || pkt.weekday >= 5) return null;

  let bucketMin: number | null = null;
  if (pkt.weekday < 4) {
    if (pkt.mins < 570 || pkt.mins > 935) return null;
    const offset = Math.min(359, Math.max(0, pkt.mins - 570));
    const step = tf === "1H" ? 60 : 240;
    bucketMin = 570 + Math.floor(offset / step) * step;
  } else if (pkt.mins >= 570 && pkt.mins <= 725) {
    const offset = Math.min(149, Math.max(0, pkt.mins - 570));
    bucketMin = tf === "1H" ? 570 + Math.floor(offset / 60) * 60 : 570;
  } else if (pkt.mins >= 870 && pkt.mins <= 995) {
    const offset = Math.min(119, Math.max(0, pkt.mins - 870));
    bucketMin = tf === "1H" ? 870 + Math.floor(offset / 60) * 60 : 870;
  }

  if (bucketMin === null) return null;
  const bHour = Math.floor(bucketMin / 60);
  const bMinute = bucketMin % 60;
  // PKT is fixed UTC+05:00 with no DST
  const utcMs = Date.UTC(pkt.year, pkt.month - 1, pkt.day, bHour - 5, bMinute, 0);
  return new Date(utcMs).toISOString().replace(/\.\d{3}Z$/, "Z");
}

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
  let lastIntradayDay: string | undefined;
  let priorDayBucketsVolume = 0;
  if (INTRADAY_TFS.has(tf)) {
    lastIntradayDay = getPktParts(last.timestamp)?.ymd ?? last.timestamp.slice(0, 10);
    for (let i = 0; i < items.length - 1; i += 1) {
      const barDay = getPktParts(items[i].timestamp)?.ymd ?? items[i].timestamp.slice(0, 10);
      if (barDay === lastIntradayDay) {
        priorDayBucketsVolume += Math.max(0, Number(items[i].volume) || 0);
      }
    }
  }
  return {
    key: `${symbol.toUpperCase()}:${tf}:${periodKey}`,
    historyLastDate,
    lastSessionVolume: cleanSessionVol,
    priorPeriodVolume: tf === "1D" ? 0 : Math.max(0, Number(last.volume) || 0),
    priorComputed: tf === "1D",
    lastIntradayDay,
    priorDayBucketsVolume,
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
    const qVolInt =
      typeof quote.volume === "number" && Number.isFinite(quote.volume) && quote.volume >= 0
        ? quote.volume
        : null;
    const qSourceTs = quote.updated_at || new Date();
    const pktParts = getPktParts(qSourceTs);
    const bucketIso =
      (tf === "1H" || tf === "4H") && !isIndex
        ? getPsxIntradayBucketUtcIso(qSourceTs, tf)
        : null;

    if (bucketIso && qDateValid && (!pktParts || qDateValid === pktParts.ymd)) {
      if (bucketIso < last.timestamp) return prevBars;
      if (bucketIso === last.timestamp) {
        const nextHigh = Math.max(last.high, qPrice);
        const nextLow = Math.min(last.low, qPrice);
        const nextClose = qPrice;
        const nextVolume =
          qVolInt !== null && baseline && baseline.lastIntradayDay === qDateValid
            ? Math.max(last.volume ?? 0, Math.max(0, qVolInt - (baseline.priorDayBucketsVolume ?? 0)))
            : (last.volume ?? 0);
        if (
          nextClose === last.close &&
          nextHigh === last.high &&
          nextLow === last.low &&
          nextVolume === last.volume
        ) {
          return prevBars;
        }
        const nextBars = prevBars.slice();
        nextBars[nextBars.length - 1] = {
          ...last,
          high: nextHigh,
          low: nextLow,
          close: nextClose,
          volume: nextVolume,
        };
        return nextBars;
      }

      const lastPktDay = getPktParts(last.timestamp)?.ymd ?? last.timestamp.slice(0, 10);
      const nextPriorDayVol =
        lastPktDay === qDateValid
          ? (baseline?.lastIntradayDay === qDateValid ? (baseline.priorDayBucketsVolume ?? 0) : 0) +
            Math.max(0, Number(last.volume) || 0)
          : 0;
      if (baseline) {
        baseline.lastIntradayDay = qDateValid;
        baseline.priorDayBucketsVolume = nextPriorDayVol;
      }
      const newVol = qVolInt !== null ? Math.max(0, qVolInt - nextPriorDayVol) : 0;
      return [
        ...prevBars,
        {
          timestamp: bucketIso,
          open: qPrice,
          high: qPrice,
          low: qPrice,
          close: qPrice,
          volume: newVol,
        },
      ];
    }

    const lastDay = getPktParts(last.timestamp)?.ymd ?? last.timestamp.slice(0, 10);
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

    const nextOpen =
      isIndex && tf === "1D"
        ? last.open > 0
          ? last.open
          : qPrice
        : tf === "1D" && (!last.open || last.open <= 0)
        ? qOpen
        : last.open;
    const nextHigh = isIndex && tf === "1D" ? Math.max(last.high, qPrice) : Math.max(last.high, qHigh);
    const nextLow = isIndex && tf === "1D" ? Math.min(last.low, qPrice) : Math.min(last.low, qLow);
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
