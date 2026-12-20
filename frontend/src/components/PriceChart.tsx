import { useCallback, useRef, useState } from "react";
import { ApiError, api } from "../services/api";
import type { PricePoint } from "../types";
import { ErrorState, formatMarketDate, formatMarketTime, formatMarketTimestamp, LoadingState } from "./ui";
import { TradingViewChart } from "./chart/TradingViewChart";
import { DEFAULT_INDICATORS_STATE, type ChartIndicatorsState } from "./chart/indicatorsMath";
import type { SettingsTarget } from "./chart/IndicatorModals";
import { usePolling } from "../hooks/usePolling";

const ranges = ["1D", "1W", "1M", "3M", "1Y", "5Y"];

export function PriceChart({ symbol, compact = false }: { symbol: string; compact?: boolean }) {
  const [range, setRange] = useState("1M");
  const [bars, setBars] = useState<PricePoint[]>([]);
  const [indicators, setIndicators] = useState<ChartIndicatorsState>(() =>
    structuredClone(DEFAULT_INDICATORS_STATE),
  );
  const [lastUpdated, setLastUpdated] = useState("");
  const [dataSource, setDataSource] = useState("kaggle");
  const [freshnessStatus, setFreshnessStatus] = useState("DATA UNAVAILABLE");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const indicatorsRef = useRef(indicators);
  indicatorsRef.current = indicators;

  const fetchHistory = useCallback(async () => {
    if (!symbol) {
      setLoading(false);
      return;
    }
    const tfUpper = range.toUpperCase();
    const cachedHistory = api.getCachedHistory(symbol, tfUpper);
    const cachedInd = api.getCachedIndicators(symbol);

    setError("");
    if (cachedHistory && cachedHistory.items?.length > 0) {
      setBars(cachedHistory.items);
      setLastUpdated(cachedHistory.last_updated ?? "");
      setDataSource(cachedHistory.data_source || "kaggle");
      setFreshnessStatus(cachedHistory.freshness_status ?? "DELAYED");
      setLoading(false);
    } else {
      setLoading(true);
    }

    try {
      const [history] = await Promise.all([
        api.history(symbol, tfUpper),
        cachedInd ? Promise.resolve(cachedInd) : api.indicators(symbol),
      ]);
      if (!history) return;
      setBars(history.items ?? []);
      setLastUpdated(history.last_updated ?? "");
      setDataSource(history.data_source || "kaggle");
      setFreshnessStatus(history.freshness_status ?? "DELAYED");
    } catch (cause) {
      const hadCache = Boolean(api.getCachedHistory(symbol, tfUpper));
      if (!hadCache) {
        setError(cause instanceof ApiError ? cause.message : "Could not load chart data.");
        setBars([]);
      }
    } finally {
      setLoading(false);
    }
  }, [symbol, range]);

  // Re-fetch history + indicators on the configured poll interval while the PSX
  // market is open so the chart receives genuine live updates (forming candle,
  // latest close/volume) without duplicating historical candles. Polling pauses
  // while the market is closed; usePolling auto-restarts at 09:30 PKT.
  usePolling(fetchHistory, true);

  if (loading) return <LoadingState label="Loading historical chart…" />;
  if (error) return <ErrorState message={error} />;
  if (!bars.length) return <div className="state-box">No historical data is available for this range.</div>;

  const active = bars[bars.length - 1];

  const handleUpdateIndicators = useCallback((next: ChartIndicatorsState) => {
    setIndicators(next);
  }, []);

  const handleOpenSettings = useCallback((_target: SettingsTarget) => {
    // Settings are managed externally; no-op for embedded chart
  }, []);

  const handleRemoveMa = useCallback((_id: string) => {
    // No-op: MAs are part of default indicators state
  }, []);

  const handleToggleIndicator = useCallback(
    (_kind: "bollinger" | "rsi" | "volume", _enabled: boolean) => {
      // No-op: indicator toggles are managed via indicators state
    },
    [],
  );

  return (
    <div className="chart-wrap">
      {!compact && (
        <div className="chart-toolbar">
          <div className="range-switcher">
            {ranges.map((item) => (
              <button
                key={item}
                className={range === item ? "selected" : ""}
                onClick={() => setRange(item)}
              >
                {item}
              </button>
            ))}
          </div>
        </div>
      )}
      <div className="chart-readout">
        <b>
          {range === "1D"
            ? formatMarketTime(active.timestamp)
            : formatMarketDate(active.timestamp, { year: "numeric", month: "short", day: "numeric" })}
        </b>
        <span>O {active.open.toFixed(2)}</span>
        <span>H {active.high.toFixed(2)}</span>
        <span>L {active.low.toFixed(2)}</span>
        <span>C {active.close.toFixed(2)}</span>
        <span>Vol {active.volume.toLocaleString()}</span>
      </div>
      <TradingViewChart
        symbol={symbol}
        timeframe={range}
        bars={bars}
        indicators={indicators}
        logScale={false}
        chartType="candles"
        onUpdateIndicators={handleUpdateIndicators}
        onOpenSettings={handleOpenSettings}
        onRemoveMa={handleRemoveMa}
        onToggleIndicator={handleToggleIndicator}
      />
      <div className="chart-disclaimer">
        {freshnessStatus} · Source: {dataSource} · {lastUpdated ? `Last updated ${formatMarketTimestamp(lastUpdated)} PKT` : "Source timestamp unavailable"}
      </div>
    </div>
  );
}
