import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Eye, EyeOff, LayoutGrid, Maximize2, RotateCcw, Settings, X, ZoomIn, ZoomOut } from "lucide-react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  LineStyle,
  PriceScaleMode,
  TickMarkType,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type LineWidth,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import type { PricePoint } from "../../types";
import { DEFAULT_RSI_HEIGHT_RATIO, isKse100Symbol } from "../../config/chartConfig";
import { BandFillPrimitive } from "./BandFillPrimitive";
import {
  computeBollingerBands,
  computeMaArray,
  computeMovingAverage,
  computeRsi,
  hexToRgba,
  type ChartIndicatorsState,
  type LineDashStyle,
} from "./indicatorsMath";
import type { SettingsTarget } from "./IndicatorModals";
import { DrawingLayer } from "./DrawingLayer";
import type { DrawingTool } from "../../services/chartDrawings";

interface TradingViewChartProps {
  symbol: string;
  timeframe: string;
  bars: PricePoint[];
  indicators: ChartIndicatorsState;
  logScale?: boolean;
  chartType?: "candles" | "line";
  rsiHeightRatio?: number;
  onPaneHeightChange?: (nextRsiRatio: number) => void;
  onResetLayout?: () => void;
  onUpdateIndicators: (next: ChartIndicatorsState) => void;
  onOpenSettings: (target: SettingsTarget) => void;
  onRemoveMa: (id: string) => void;
  onToggleIndicator: (kind: "bollinger" | "rsi" | "volume", enabled: boolean) => void;
  onToggleFocus?: () => void;
}

export function clampRsiRatio(ratio: number | undefined | null): number {
  if (typeof ratio !== "number" || !Number.isFinite(ratio)) return DEFAULT_RSI_HEIGHT_RATIO;
  return Math.max(0.12, Math.min(0.75, Math.round(ratio * 1000) / 1000));
}

function toUtcDateFromChartTime(time: Time): Date | null {
  if (typeof time === "number" && Number.isFinite(time)) {
    return new Date(time * 1000);
  }
  if (typeof time === "string") {
    const parsed = Date.parse(`${time.slice(0, 10)}T00:00:00Z`);
    return Number.isNaN(parsed) ? null : new Date(parsed);
  }
  if (time && typeof time === "object" && "year" in time && "month" in time && "day" in time) {
    return new Date(Date.UTC(time.year, time.month - 1, time.day));
  }
  return null;
}

function applyPaneProportions(chart: IChartApi | null, rsiRatio: number): void {
  if (!chart) return;
  const panes = chart.panes();
  if (panes.length >= 2) {
    const clamped = clampRsiRatio(rsiRatio);
    panes[0].setStretchFactor(Number((1 - clamped).toFixed(4)));
    panes[1].setStretchFactor(Number(clamped.toFixed(4)));
  } else if (panes.length === 1) {
    panes[0].setStretchFactor(1.0);
  }
}

interface HoveredReadout {
  index: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  change: number;
  changePct: number;
}

function toChartTime(ts: string, isIntraday: boolean): Time {
  if (isIntraday) {
    return Math.floor(Date.parse(ts) / 1000) as UTCTimestamp;
  }
  return ts.slice(0, 10) as Time;
}

function toLineStyle(style: LineDashStyle): LineStyle {
  if (style === "dashed") return LineStyle.Dashed;
  if (style === "dotted") return LineStyle.Dotted;
  return LineStyle.Solid;
}

function toLineWidth(w: number): LineWidth {
  return Math.max(1, Math.min(4, Math.round(w))) as LineWidth;
}

function formatCompactVolume(vol: number): string {
  if (vol >= 1_000_000_000) return `${(vol / 1_000_000_000).toFixed(2)}B`;
  if (vol >= 1_000_000) return `${(vol / 1_000_000).toFixed(2)}M`;
  if (vol >= 1_000) return `${(vol / 1_000).toFixed(2)}K`;
  return String(vol);
}

function isDesktopViewport(): boolean {
  return typeof window === "undefined" || window.innerWidth > 820;
}

function chartTimeKey(time: Time | undefined): string {
  if (time === undefined) return "";
  return typeof time === "object" ? JSON.stringify(time) : String(time);
}

function initialVisibleCount(timeframe: string, total: number, containerWidth?: number): number {
  const tf = timeframe.toUpperCase();
  if (!isDesktopViewport()) {
    if (tf === "1D") return Math.min(total, 250); // ~1 full trading year
    if (tf === "1W") return Math.min(total, 120); // ~2.5 years weekly candles
    if (tf === "1M") return Math.min(total, 64);  // Show all available months (~5.5 years) on 1M
    if (tf === "3M") return Math.min(total, 24);  // ~6 years quarterly
    if (tf === "1Y") return Math.min(total, 12);
    if (tf === "4H") return Math.min(total, 160);
    if (tf === "1H") return Math.min(total, 160);
    if (tf === "15M") return Math.min(total, 140);
    if (tf === "5M") return Math.min(total, 120);
    return Math.min(total, 100);
  }

  // Desktop width-aware scaling: compute visible candle count from available plot width
  const plotWidth = Math.max(360, (containerWidth && containerWidth > 0 ? containerWidth : 960) - 64);
  const fitCount = (pitchPx: number, rightBars: number, minBars: number, maxBars: number): number => {
    const estimated = Math.floor(plotWidth / pitchPx - rightBars);
    return Math.min(total, Math.max(minBars, Math.min(maxBars, estimated)));
  };

  if (tf === "1W") return fitCount(5.0, 4, 95, 260);
  if (tf === "1D") return fitCount(5.8, 4, 100, 260);
  if (tf === "1M") return fitCount(7.5, 4, 60, 160);
  if (tf === "3M") return fitCount(13.5, 3, 24, 72);
  if (tf === "1Y") return fitCount(18.0, 2, 10, 40);
  if (tf === "4H" || tf === "1H") return fitCount(5.8, 4, 90, 220);
  if (tf === "15M") return fitCount(6.0, 4, 80, 200);
  if (tf === "5M") return fitCount(6.2, 4, 75, 180);
  return fitCount(6.0, 4, 80, 200);
}

function applyInitialVisibleRange(
  chart: IChartApi,
  timeframe: string,
  barCount: number,
  containerWidth?: number,
): void {
  const desktop = isDesktopViewport();
  const visibleCount = initialVisibleCount(timeframe, barCount, containerWidth);
  if (barCount > visibleCount) {
    chart.timeScale().setVisibleLogicalRange({
      from: barCount - visibleCount - 0.5,
      to: barCount + (desktop ? 3.5 : 2.5),
    });
  } else if (barCount < 25) {
    chart.timeScale().setVisibleLogicalRange({
      from: barCount - 30,
      to: barCount + (desktop ? 3 : 5),
    });
  } else {
    chart.timeScale().fitContent();
  }
}

interface ChartSeriesBag {
  viewKey: string;
  lastLen: number;
  lastFirstTimeKey: string;
  lastTailTimeKey: string;
  lastCleanBars: PricePoint[];
  candleSeries: ISeriesApi<"Candlestick", Time>;
  mainLineSeries: ISeriesApi<"Line", Time>;
  bbUpperSeries: ISeriesApi<"Line", Time> | null;
  bbLowerSeries: ISeriesApi<"Line", Time> | null;
  bbBasisSeries: ISeriesApi<"Line", Time> | null;
  bbFillPrimitive: BandFillPrimitive | null;
  maEntries: Array<{ id: string; series: ISeriesApi<"Line", Time> }>;
  volSeries: ISeriesApi<"Histogram", Time> | null;
  volMaSeries: ISeriesApi<"Line", Time> | null;
  rsiSeries: ISeriesApi<"Line", Time> | null;
  rsiFillPrimitive: BandFillPrimitive | null;
  rsiMaSeries: ISeriesApi<"Line", Time> | null;
}

export function TradingViewChart({
  symbol,
  timeframe,
  bars,
  indicators,
  logScale = true,
  chartType = "candles",
  rsiHeightRatio = DEFAULT_RSI_HEIGHT_RATIO,
  onPaneHeightChange,
  onResetLayout,
  onUpdateIndicators,
  onOpenSettings,
  onRemoveMa,
  onToggleIndicator,
  onToggleFocus,
}: TradingViewChartProps) {
  void chartType;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick", Time> | null>(null);
  const seriesBagRef = useRef<ChartSeriesBag | null>(null);
  const timeKeyToIndexRef = useRef<Map<string, number>>(new Map());
  const lastViewKeyRef = useRef<string>("");
  const savedLogicalRangeRef = useRef<{ from: number; to: number } | null>(null);
  const userAdjustedRangeRef = useRef<boolean>(false);
  const rsiHeightRatioRef = useRef<number>(clampRsiRatio(rsiHeightRatio));
  const logScaleRef = useRef<boolean>(logScale);
  const onPaneHeightChangeRef = useRef(onPaneHeightChange);
  rsiHeightRatioRef.current = clampRsiRatio(rsiHeightRatio);
  logScaleRef.current = logScale;
  onPaneHeightChangeRef.current = onPaneHeightChange;
  const [chartReady, setChartReady] = useState(false);

  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const [pinnedIdx, setPinnedIdx] = useState<number | null>(null);
  const [drawingDeselectSignal, setDrawingDeselectSignal] = useState(0);
  const drawingToolActiveRef = useRef<boolean>(false);
  const lastDrawingInteractMsRef = useRef<number>(0);
  const handleDrawingToolModeChange = useCallback((nextTool: DrawingTool) => {
    drawingToolActiveRef.current = nextTool !== "cursor";
  }, []);
  const handleDrawingInteraction = useCallback(() => {
    lastDrawingInteractMsRef.current = Date.now();
  }, []);
  const [paneOffsets, setPaneOffsets] = useState<{ rsiTop: number }>({
    rsiTop: 450,
  });

  useEffect(() => {
    setPinnedIdx(null);
  }, [symbol, timeframe]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target;
      if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) {
        return;
      }
      if (event.key === "Escape") {
        setPinnedIdx(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const isIntraday = useMemo(
    () => ["5m", "15m", "1H", "4H"].includes(timeframe),
    [timeframe],
  );

  // Deduplicate and ensure strict ascending order for lightweight-charts
  const normalizedData = useMemo(() => {
    const seen = new Set<string | number>();
    const cleanBars: PricePoint[] = [];
    const chartTimes: Time[] = [];

    const sorted = [...bars].sort((a, b) => a.timestamp.localeCompare(b.timestamp));
    for (const bar of sorted) {
      const t = toChartTime(bar.timestamp, isIntraday);
      const key = typeof t === "object" ? JSON.stringify(t) : t;
      if (seen.has(key)) continue;
      if (isIntraday && Number.isNaN(t)) continue;
      seen.add(key);
      cleanBars.push(bar);
      chartTimes.push(t);
    }
    return { cleanBars, chartTimes };
  }, [bars, isIntraday]);

  const { cleanBars, chartTimes } = normalizedData;
  const isCloseOnlyIndex = isKse100Symbol(symbol) && !cleanBars.some((b) => b.high > b.low);
  const hasBars = cleanBars.length > 0;

  // Compute all indicator series arrays aligned 1:1 with cleanBars
  const computed = useMemo(() => {
    const maArrays = indicators.mas.map((ma) => ({
      config: ma,
      values: computeMovingAverage(cleanBars, ma.length, ma.source, ma.type, ma.offset),
    }));

    const bb = indicators.bollinger.enabled
      ? computeBollingerBands(
          cleanBars,
          indicators.bollinger.length,
          indicators.bollinger.source,
          indicators.bollinger.basisType,
          indicators.bollinger.stdDev,
          indicators.bollinger.offset,
        )
      : null;

    const rsiData = indicators.rsi.enabled
      ? computeRsi(cleanBars, indicators.rsi.length, indicators.rsi.source, indicators.rsi.maType, indicators.rsi.maLength)
      : null;

    const volMa =
      indicators.volume.enabled && indicators.volume.showMa
        ? computeMaArray(
            cleanBars.map((b) => b.volume),
            indicators.volume.maLength,
            "SMA",
          )
        : null;

    return { maArrays, bb, rsiData, volMa };
  }, [cleanBars, indicators]);

  const latestDataRef = useRef({
    cleanBars,
    chartTimes,
    computed,
    indicators,
    isCloseOnlyIndex,
    timeframe,
  });
  latestDataRef.current = {
    cleanBars,
    chartTimes,
    computed,
    indicators,
    isCloseOnlyIndex,
    timeframe,
  };

  // Active readout for OHLC + indicator legend values
  const activeIdx = pinnedIdx !== null && pinnedIdx >= 0 && pinnedIdx < cleanBars.length
    ? pinnedIdx
    : hoveredIdx !== null && hoveredIdx >= 0 && hoveredIdx < cleanBars.length
      ? hoveredIdx
      : cleanBars.length - 1;

  const activeReadout = useMemo<HoveredReadout | null>(() => {
    if (activeIdx < 0 || !cleanBars[activeIdx]) return null;
    const bar = cleanBars[activeIdx];
    const prevClose = activeIdx > 0 ? cleanBars[activeIdx - 1].close : bar.open;
    const change = bar.close - prevClose;
    const changePct = prevClose > 0 ? (change / prevClose) * 100 : 0;
    return {
      index: activeIdx,
      open: bar.open,
      high: bar.high,
      low: bar.low,
      close: bar.close,
      volume: bar.volume,
      change,
      changePct,
    };
  }, [cleanBars, activeIdx]);

  // Create & manage TradingView Lightweight Chart + Panes + Series
  useEffect(() => {
    const container = containerRef.current;
    const initial = latestDataRef.current;
    if (!container || initial.cleanBars.length === 0) return;

    const curBars = initial.cleanBars;
    const curTimes = initial.chartTimes;
    const curComputed = initial.computed;
    const curIndicators = initial.indicators;
    const curCloseOnly = initial.isCloseOnlyIndex;
    const desktop = isDesktopViewport();

    const viewKey = `${symbol}:${timeframe}`;
    const isSameView = lastViewKeyRef.current === viewKey;
    if (isSameView && chartRef.current) {
      const range = chartRef.current.timeScale().getVisibleLogicalRange();
      if (range) savedLogicalRangeRef.current = { from: range.from, to: range.to };
    } else {
      savedLogicalRangeRef.current = null;
      userAdjustedRangeRef.current = false;
    }

    const chart = createChart(container, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "#ffffff" },
        textColor: "#131722",
        fontFamily: "-apple-system, BlinkMacSystemFont, 'Trebuchet MS', Roboto, Ubuntu, sans-serif",
        fontSize: desktop ? 11 : 12,
        panes: {
          enableResize: true,
          separatorColor: "#e0e3eb",
          separatorHoverColor: "#c5ccd8",
        },
      },
      grid: {
        vertLines: { visible: false },
        horzLines: { visible: false },
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: {
          color: "#9598a1",
          width: 1,
          style: LineStyle.Dashed,
          labelBackgroundColor: "#2962ff",
        },
        horzLine: {
          color: "#9598a1",
          width: 1,
          style: LineStyle.Dashed,
          labelBackgroundColor: "#2962ff",
        },
      },
      rightPriceScale: {
        borderColor: "#ebedf2",
        mode: logScaleRef.current ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
        autoScale: true,
        scaleMargins: {
          top: desktop ? 0.06 : 0.08,
          bottom: desktop ? 0.14 : 0.28,
        },
        alignLabels: true,
      },
      timeScale: {
        borderColor: "#ebedf2",
        timeVisible: isIntraday,
        secondsVisible: false,
        rightOffset: desktop ? 4 : 16,
        barSpacing: desktop ? 5.2 : 6,
        minBarSpacing: desktop ? 0.35 : 0.5,
        maxBarSpacing: 32,
        lockVisibleTimeRangeOnResize: true,
        shiftVisibleRangeOnNewBar: false,
        tickMarkFormatter: (time: Time, tickMarkType: TickMarkType) => {
          const d = toUtcDateFromChartTime(time);
          if (!d) return null;
          const tz = isIntraday ? "Asia/Karachi" : "UTC";
          if (tickMarkType === TickMarkType.Year) {
            return isIntraday
              ? d.toLocaleString("en-US", { year: "numeric", timeZone: tz })
              : String(d.getUTCFullYear());
          }
          if (tickMarkType === TickMarkType.Month) {
            return d.toLocaleString("en-US", { month: "short", timeZone: tz });
          }
          if (tickMarkType === TickMarkType.DayOfMonth) {
            const logical = chartRef.current?.timeScale().getVisibleLogicalRange();
            const curLen = latestDataRef.current.cleanBars.length;
            const visibleCount = logical ? logical.to - logical.from : initialVisibleCount(timeframe, curLen, container.clientWidth);
            const zoomThreshold = isIntraday ? 90 : 40;
            if (visibleCount <= zoomThreshold) {
              return isIntraday
                ? d.toLocaleString("en-US", { day: "numeric", timeZone: tz })
                : String(d.getUTCDate());
            }
            return "";
          }
          if (tickMarkType === TickMarkType.Time || tickMarkType === TickMarkType.TimeWithSeconds) {
            const logical = chartRef.current?.timeScale().getVisibleLogicalRange();
            const visibleCount = logical ? logical.to - logical.from : 120;
            if (visibleCount <= 180) {
              const t = d.toLocaleTimeString("en-GB", {
                timeZone: "Asia/Karachi",
                hour: "2-digit",
                minute: "2-digit",
                hour12: false,
              });
              if (t === "00:00") return "";
              return t;
            }
            return "";
          }
          return null;
        },
      },
      localization: isIntraday
        ? {
            timeFormatter: (time: Time) => {
              const d = toUtcDateFromChartTime(time);
              if (!d) return "";
              const datePart = d.toLocaleDateString("en-GB", {
                timeZone: "Asia/Karachi",
                day: "2-digit",
                month: "short",
                year: "2-digit",
              });
              const timePart = d.toLocaleTimeString("en-GB", {
                timeZone: "Asia/Karachi",
                hour: "2-digit",
                minute: "2-digit",
                hour12: false,
              });
              return `${datePart} ${timePart}`;
            },
          }
        : undefined,
      kineticScroll: {
        mouse: true,
        touch: true,
      },
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: true,
      },
      handleScale: {
        axisPressedMouseMove: { time: true, price: true },
        mouseWheel: true,
        pinch: true,
        axisDoubleClickReset: { time: true, price: true },
      },
    });
    chartRef.current = chart;
    setChartReady(false);

    // --- PANE 0: Main Candlestick / Line Chart ---
    const showLine = chartType === "line" || curCloseOnly;
    const candleSeries = chart.addSeries(
      CandlestickSeries,
      {
        upColor: "#089981",
        downColor: "#f23645",
        borderVisible: true,
        borderUpColor: "#089981",
        borderDownColor: "#f23645",
        wickVisible: true,
        wickUpColor: "#089981",
        wickDownColor: "#f23645",
        priceLineVisible: !showLine,
        priceLineColor: "#2962ff",
        priceLineStyle: LineStyle.Dashed,
        priceLineWidth: 1,
        lastValueVisible: !showLine,
        visible: !showLine,
      },
      0,
    );
    const mainLineSeries = chart.addSeries(
      LineSeries,
      {
        color: "#2962ff",
        lineWidth: 2,
        priceLineVisible: showLine,
        priceLineColor: "#2962ff",
        priceLineStyle: LineStyle.Dashed,
        lastValueVisible: showLine,
        crosshairMarkerVisible: true,
        visible: showLine,
      },
      0,
    );
    mainLineSeries.setData(curBars.map((bar, i) => ({ time: curTimes[i], value: bar.close })));
    candleSeries.setData(
      curBars.map((b, i) =>
        curCloseOnly
          ? { time: curTimes[i], open: b.close, high: b.close, low: b.close, close: b.close }
          : { time: curTimes[i], open: b.open, high: b.high, low: b.low, close: b.close },
      ),
    );
    candleSeriesRef.current = candleSeries;
    setChartReady(true);

    // Bollinger Bands Overlay on Pane 0
    let bbUpperSeries: ISeriesApi<"Line", Time> | null = null;
    let bbLowerSeries: ISeriesApi<"Line", Time> | null = null;
    let bbBasisSeries: ISeriesApi<"Line", Time> | null = null;
    let bbFillPrimitive: BandFillPrimitive | null = null;
    if (curIndicators.bollinger.enabled && curComputed.bb && curIndicators.bollinger.visible) {
      const bbCfg = curIndicators.bollinger;
      const bbUpperData = curBars
        .map((_, i) => (curComputed.bb!.upper[i] != null ? { time: curTimes[i], value: curComputed.bb!.upper[i]! } : null))
        .filter((x): x is { time: Time; value: number } => x !== null);
      const bbBasisData = curBars
        .map((_, i) => (curComputed.bb!.basis[i] != null ? { time: curTimes[i], value: curComputed.bb!.basis[i]! } : null))
        .filter((x): x is { time: Time; value: number } => x !== null);
      const bbLowerData = curBars
        .map((_, i) => (curComputed.bb!.lower[i] != null ? { time: curTimes[i], value: curComputed.bb!.lower[i]! } : null))
        .filter((x): x is { time: Time; value: number } => x !== null);

      if (bbCfg.showUpper !== false) {
        bbUpperSeries = chart.addSeries(
          LineSeries,
          {
            color: bbCfg.upperColor || bbCfg.bandColor,
            lineWidth: toLineWidth(bbCfg.upperLineWidth ?? bbCfg.lineWidth),
            lineStyle: toLineStyle(bbCfg.upperLineStyle || bbCfg.lineStyle),
            priceLineVisible: false,
            lastValueVisible: true,
            crosshairMarkerVisible: false,
          },
          0,
        );
        bbUpperSeries.setData(bbUpperData);
      }

      if (bbCfg.showLower !== false) {
        bbLowerSeries = chart.addSeries(
          LineSeries,
          {
            color: bbCfg.lowerColor || bbCfg.bandColor,
            lineWidth: toLineWidth(bbCfg.lowerLineWidth ?? bbCfg.lineWidth),
            lineStyle: toLineStyle(bbCfg.lowerLineStyle || bbCfg.lineStyle),
            priceLineVisible: false,
            lastValueVisible: true,
            crosshairMarkerVisible: false,
          },
          0,
        );
        bbLowerSeries.setData(bbLowerData);
      }

      if (bbCfg.showBasis) {
        bbBasisSeries = chart.addSeries(
          LineSeries,
          {
            color: bbCfg.basisColor,
            lineWidth: toLineWidth(bbCfg.basisLineWidth ?? bbCfg.lineWidth),
            lineStyle: toLineStyle(bbCfg.basisLineStyle || bbCfg.lineStyle),
            priceLineVisible: false,
            lastValueVisible: true,
            crosshairMarkerVisible: false,
          },
          0,
        );
        bbBasisSeries.setData(bbBasisData);
      }

      if (bbCfg.showFill && bbCfg.showUpper !== false && bbCfg.showLower !== false && bbUpperSeries) {
        bbFillPrimitive = new BandFillPrimitive(hexToRgba(bbCfg.fillColor, bbCfg.fillOpacity));
        bbUpperSeries.attachPrimitive(bbFillPrimitive);
        const cloudPoints = curBars
          .map((_, i) => {
            const up = curComputed.bb!.upper[i];
            const lo = curComputed.bb!.lower[i];
            return up != null && lo != null ? { time: curTimes[i], upper: up, lower: lo } : null;
          })
          .filter((x): x is { time: Time; upper: number; lower: number } => x !== null);
        bbFillPrimitive.setData(cloudPoints);
      }
    }

    // Moving Averages Overlay on Pane 0 — single continuous solid lines
    const maEntries: Array<{ id: string; series: ISeriesApi<"Line", Time> }> = [];
    for (const ma of curComputed.maArrays) {
      if (!ma.config.visible) continue;
      const maSeries = chart.addSeries(
        LineSeries,
        {
          color: ma.config.color,
          lineWidth: toLineWidth(ma.config.lineWidth),
          lineStyle: LineStyle.Solid,
          lineVisible: true,
          pointMarkersVisible: false,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: true,
        },
        0,
      );
      const pts = curBars
        .map((_, i) => (ma.values[i] != null ? { time: curTimes[i], value: ma.values[i]! } : null))
        .filter((x): x is { time: Time; value: number } => x !== null);
      maSeries.setData(pts);
      maEntries.push({ id: ma.config.id, series: maSeries });
    }

    // --- Volume Histogram (Overlaid at bottom of Pane 0, like TradingView) ---
    let volSeries: ISeriesApi<"Histogram", Time> | null = null;
    let volMaSeries: ISeriesApi<"Line", Time> | null = null;
    if (curIndicators.volume.enabled && !curCloseOnly) {
      const vCfg = curIndicators.volume;
      volSeries = chart.addSeries(
        HistogramSeries,
        {
          priceFormat: { type: "volume" },
          priceScaleId: "volume",
          priceLineVisible: false,
          lastValueVisible: false,
        },
        0,
      );

      if (vCfg.visible) {
        volSeries.setData(
          curBars.map((b, i) => {
            const isUp =
              vCfg.colorMode === "prevClose"
                ? b.close >= (i > 0 ? curBars[i - 1].close : b.open)
                : b.close >= b.open;
            return {
              time: curTimes[i],
              value: b.volume,
              color: hexToRgba(isUp ? vCfg.upColor : "#e91e63", vCfg.opacity),
            };
          }),
        );

        if (vCfg.showMa && curComputed.volMa) {
          volMaSeries = chart.addSeries(
            LineSeries,
            {
              color: vCfg.maColor,
              lineWidth: 1,
              priceScaleId: "volume",
              priceLineVisible: false,
              lastValueVisible: false,
              crosshairMarkerVisible: false,
            },
            0,
          );
          volMaSeries.setData(
            curBars
              .map((_, i) => (curComputed.volMa![i] != null ? { time: curTimes[i], value: curComputed.volMa![i]! } : null))
              .filter((x): x is { time: Time; value: number } => x !== null),
          );
        }
      }
      const volScale = chart.panes()[0]?.priceScale("volume") ?? chart.priceScale("volume", 0);
      volScale?.applyOptions({
        scaleMargins: { top: desktop ? 0.84 : 0.72, bottom: 0 },
      });
    }

    // --- PANE 1 (optional): RSI Oscillator — single continuous solid line ---
    let rsiPaneIdx: number | null = null;
    let rsiSeries: ISeriesApi<"Line", Time> | null = null;
    let rsiFillPrimitive: BandFillPrimitive | null = null;
    let rsiMaSeries: ISeriesApi<"Line", Time> | null = null;
    if (curIndicators.rsi.enabled && curComputed.rsiData) {
      rsiPaneIdx = 1;
      const rCfg = curIndicators.rsi;
      rsiSeries = chart.addSeries(
        LineSeries,
        {
          color: rCfg.visible ? rCfg.color : "transparent",
          lineWidth: toLineWidth(rCfg.lineWidth),
          lineStyle: toLineStyle(rCfg.lineStyle || "solid"),
          lineVisible: rCfg.visible,
          pointMarkersVisible: false,
          priceLineVisible: false,
          lastValueVisible: rCfg.visible,
          crosshairMarkerVisible: true,
        },
        rsiPaneIdx,
      );

      if (rCfg.visible) {
        rsiSeries.setData(
          curBars
            .map((_, i) => (curComputed.rsiData!.rsi[i] != null ? { time: curTimes[i], value: curComputed.rsiData!.rsi[i]! } : null))
            .filter((x): x is { time: Time; value: number } => x !== null),
        );

        if (rCfg.showUpper !== false) {
          rsiSeries.createPriceLine({
            price: rCfg.upperLevel,
            color: rCfg.upperColor || "#089981",
            lineWidth: 1,
            lineStyle: toLineStyle(rCfg.upperLineStyle || "dashed"),
            axisLabelVisible: true,
            title: "",
          });
        }

        if (rCfg.showLower !== false) {
          rsiSeries.createPriceLine({
            price: rCfg.lowerLevel,
            color: rCfg.lowerColor || "#089981",
            lineWidth: 1,
            lineStyle: toLineStyle(rCfg.lowerLineStyle || "dashed"),
            axisLabelVisible: true,
            title: "",
          });
        }

        if (rCfg.showMiddle) {
          rsiSeries.createPriceLine({
            price: rCfg.middleLevel ?? 50,
            color: rCfg.middleColor || "#787b86",
            lineWidth: 1,
            lineStyle: toLineStyle(rCfg.middleLineStyle || "dotted"),
            axisLabelVisible: true,
            title: "",
          });
        }

        if (rCfg.showFill && rCfg.showUpper !== false && rCfg.showLower !== false) {
          rsiFillPrimitive = new BandFillPrimitive(hexToRgba("#7e57c2", 0.1));
          rsiSeries.attachPrimitive(rsiFillPrimitive);
          const bandPts = curBars
            .map((_, i) =>
              curComputed.rsiData!.rsi[i] != null
                ? { time: curTimes[i], upper: rCfg.upperLevel, lower: rCfg.lowerLevel }
                : null,
            )
            .filter((x): x is { time: Time; upper: number; lower: number } => x !== null);
          rsiFillPrimitive.setData(bandPts);
        }

        if (rCfg.maType !== "None") {
          rsiMaSeries = chart.addSeries(
            LineSeries,
            {
              color: rCfg.maColor,
              lineWidth: 1,
              lineStyle: LineStyle.Solid,
              lineVisible: true,
              pointMarkersVisible: false,
              priceLineVisible: false,
              lastValueVisible: false,
              crosshairMarkerVisible: false,
            },
            rsiPaneIdx,
          );
          rsiMaSeries.setData(
            curBars
              .map((_, i) => (curComputed.rsiData!.ma[i] != null ? { time: curTimes[i], value: curComputed.rsiData!.ma[i]! } : null))
              .filter((x): x is { time: Time; value: number } => x !== null),
          );
        }
      }
      chart.panes()[rsiPaneIdx]?.priceScale("right").applyOptions({
        scaleMargins: { top: 0.08, bottom: 0.08 },
      });
    }

    seriesBagRef.current = {
      viewKey,
      lastLen: curBars.length,
      lastFirstTimeKey: chartTimeKey(curTimes[0]),
      lastTailTimeKey: chartTimeKey(curTimes[curTimes.length - 1]),
      lastCleanBars: curBars,
      candleSeries,
      mainLineSeries,
      bbUpperSeries,
      bbLowerSeries,
      bbBasisSeries,
      bbFillPrimitive,
      maEntries,
      volSeries,
      volMaSeries,
      rsiSeries,
      rsiFillPrimitive,
      rsiMaSeries,
    };

    // Apply persisted TradingView pane stretch proportions (default ~72% main, 28% RSI)
    applyPaneProportions(chart, rsiHeightRatioRef.current);

    // Restore pan/zoom if merely adjusting indicators; fit width-aware range for new symbol/timeframe
    let suppressRangeTrack = true;
    if (isSameView && savedLogicalRangeRef.current) {
      chart.timeScale().setVisibleLogicalRange(savedLogicalRangeRef.current);
    } else {
      applyInitialVisibleRange(chart, timeframe, curBars.length, container.clientWidth);
    }
    lastViewKeyRef.current = viewKey;
    requestAnimationFrame(() => {
      suppressRangeTrack = false;
    });

    const handleLogicalRangeChange = (range: { from: number; to: number } | null) => {
      if (suppressRangeTrack || !range) return;
      userAdjustedRangeRef.current = true;
      savedLogicalRangeRef.current = { from: range.from, to: range.to };
    };
    chart.timeScale().subscribeVisibleLogicalRangeChange(handleLogicalRangeChange);

    // Crosshair hover lookup via mutable ref so live bar appends stay interactive
    const nextLookup = new Map<string, number>();
    curTimes.forEach((t, i) => {
      nextLookup.set(chartTimeKey(t), i);
    });
    timeKeyToIndexRef.current = nextLookup;

    const handleCrosshair = (param: { time?: Time }) => {
      if (!param.time) {
        setHoveredIdx(null);
        return;
      }
      const key = chartTimeKey(param.time);
      const idx = timeKeyToIndexRef.current.get(key);
      setHoveredIdx(idx ?? null);
    };
    chart.subscribeCrosshairMove(handleCrosshair);

    // Sync floating sub-pane labels after lightweight-charts settles pane heights
    const syncPanePositions = () => {
      const currentPanes = chart.panes();
      if (currentPanes.length < 2) return;
      const h0 = currentPanes[0]?.getHeight();
      if (typeof h0 !== "number" || h0 <= 0) return;
      const nextRsi = Math.round(h0 + 6);
      setPaneOffsets((prev) =>
        prev.rsiTop === nextRsi ? prev : { rsiTop: nextRsi },
      );
    };

    let rafId2 = 0;
    const rafId = requestAnimationFrame(() => {
      applyPaneProportions(chart, rsiHeightRatioRef.current);
      syncPanePositions();
      rafId2 = requestAnimationFrame(() => syncPanePositions());
    });
    const resizeObs = new ResizeObserver(() => {
      syncPanePositions();
      requestAnimationFrame(() => syncPanePositions());
    });
    resizeObs.observe(container);

    // Capture manual pane separator drag (mouse or touch) and track pointer movement
    let dragActive = false;
    let pointerDownX = 0;
    let pointerDownY = 0;
    let maxPointerDist = 0;
    const handlePointerDown = (event: PointerEvent) => {
      dragActive = true;
      pointerDownX = event.clientX;
      pointerDownY = event.clientY;
      maxPointerDist = 0;
    };
    const handleContainerPointerMove = (event: PointerEvent) => {
      if (!dragActive) return;
      const dist = Math.hypot(event.clientX - pointerDownX, event.clientY - pointerDownY);
      if (dist > maxPointerDist) maxPointerDist = dist;
    };
    const commitDraggedPaneHeight = () => {
      if (!dragActive) return;
      dragActive = false;
      requestAnimationFrame(() => {
        const currentPanes = chart.panes();
        if (currentPanes.length < 2) return;
        const h0 = currentPanes[0].getHeight();
        const h1 = currentPanes[1].getHeight();
        const total = h0 + h1;
        if (total > 40 && h1 > 10) {
          const measured = clampRsiRatio(h1 / total);
          if (Math.abs(measured - rsiHeightRatioRef.current) >= 0.008) {
            rsiHeightRatioRef.current = measured;
            onPaneHeightChangeRef.current?.(measured);
          }
          syncPanePositions();
        }
      });
    };
    const handleChartClick = (param: { time?: Time }) => {
      if (Date.now() - lastDrawingInteractMsRef.current < 250) return;
      if (maxPointerDist > 6) return;
      if (drawingToolActiveRef.current) return;
      setDrawingDeselectSignal((n) => n + 1);
      if (!param.time) {
        setPinnedIdx(null);
        return;
      }
      const key = chartTimeKey(param.time);
      const idx = timeKeyToIndexRef.current.get(key);
      if (idx === undefined) {
        setPinnedIdx(null);
        return;
      }
      setPinnedIdx((prev) => (prev === idx ? null : idx));
    };
    const handleContainerClick = () => {
      if (Date.now() - lastDrawingInteractMsRef.current < 250) return;
      if (maxPointerDist > 6) return;
      if (drawingToolActiveRef.current) return;
      setDrawingDeselectSignal((n) => n + 1);
    };
    chart.subscribeClick(handleChartClick);
    container.addEventListener("click", handleContainerClick);
    container.addEventListener("pointerdown", handlePointerDown);
    container.addEventListener("pointermove", handleContainerPointerMove);
    window.addEventListener("pointerup", commitDraggedPaneHeight);
    window.addEventListener("pointercancel", commitDraggedPaneHeight);

    // Prevent outer window scroll while mouse wheel zooms over chart canvas
    const handleWheel = (e: WheelEvent) => {
      e.preventDefault();
    };
    container.addEventListener("wheel", handleWheel, { passive: false });

    // Double click to reset view
    const handleDblClick = () => {
      resetZoom();
    };
    container.addEventListener("dblclick", handleDblClick);

    return () => {
      container.removeEventListener("click", handleContainerClick);
      container.removeEventListener("pointerdown", handlePointerDown);
      container.removeEventListener("pointermove", handleContainerPointerMove);
      window.removeEventListener("pointerup", commitDraggedPaneHeight);
      window.removeEventListener("pointercancel", commitDraggedPaneHeight);
      container.removeEventListener("wheel", handleWheel);
      container.removeEventListener("dblclick", handleDblClick);
      cancelAnimationFrame(rafId);
      cancelAnimationFrame(rafId2);
      resizeObs.disconnect();
      chart.unsubscribeClick(handleChartClick);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(handleLogicalRangeChange);
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      seriesBagRef.current = null;
      setChartReady(false);
    };
  }, [hasBars, symbol, timeframe, chartType, indicators, isIntraday, isCloseOnlyIndex]);

  // Incremental live data sync: updates forming candle & indicators in-place without recreating chart or resetting zoom
  useEffect(() => {
    const chart = chartRef.current;
    const bag = seriesBagRef.current;
    const container = containerRef.current;
    if (!chartReady || !chart || !bag || cleanBars.length === 0) return;

    const viewKey = `${symbol}:${timeframe}`;
    if (bag.viewKey !== viewKey || bag.lastCleanBars === cleanBars) return;

    const nextLookup = new Map<string, number>();
    chartTimes.forEach((t, i) => {
      nextLookup.set(chartTimeKey(t), i);
    });
    timeKeyToIndexRef.current = nextLookup;

    const prevLen = bag.lastLen;
    const firstKey = chartTimeKey(chartTimes[0]);
    const tailIdx = cleanBars.length - 1;
    const tailTime = chartTimes[tailIdx];
    const tailKey = chartTimeKey(tailTime);
    const prevTailStillMatches =
      cleanBars.length === prevLen &&
      firstKey === bag.lastFirstTimeKey &&
      tailKey === bag.lastTailTimeKey;
    const appendedSingleBar =
      cleanBars.length === prevLen + 1 &&
      prevLen > 0 &&
      firstKey === bag.lastFirstTimeKey &&
      chartTimeKey(chartTimes[prevLen - 1]) === bag.lastTailTimeKey;

    if (prevTailStillMatches || appendedSingleBar) {
      const b = cleanBars[tailIdx];
      bag.candleSeries.update(
        isCloseOnlyIndex
          ? { time: tailTime, open: b.close, high: b.close, low: b.close, close: b.close }
          : { time: tailTime, open: b.open, high: b.high, low: b.low, close: b.close },
      );
      bag.mainLineSeries.update({ time: tailTime, value: b.close });

      if (computed.bb) {
        const up = computed.bb.upper[tailIdx];
        const lo = computed.bb.lower[tailIdx];
        const basis = computed.bb.basis[tailIdx];
        if (bag.bbUpperSeries && up != null) bag.bbUpperSeries.update({ time: tailTime, value: up });
        if (bag.bbLowerSeries && lo != null) bag.bbLowerSeries.update({ time: tailTime, value: lo });
        if (bag.bbBasisSeries && basis != null) bag.bbBasisSeries.update({ time: tailTime, value: basis });
        if (bag.bbFillPrimitive) {
          bag.bbFillPrimitive.setData(
            cleanBars
              .map((_, i) => {
                const u = computed.bb!.upper[i];
                const l = computed.bb!.lower[i];
                return u != null && l != null ? { time: chartTimes[i], upper: u, lower: l } : null;
              })
              .filter((x): x is { time: Time; upper: number; lower: number } => x !== null),
          );
        }
      }

      for (const ma of computed.maArrays) {
        if (!ma.config.visible) continue;
        const entry = bag.maEntries.find((m) => m.id === ma.config.id);
        const val = ma.values[tailIdx];
        if (entry && val != null) entry.series.update({ time: tailTime, value: val });
      }

      if (bag.volSeries && indicators.volume.visible) {
        const vCfg = indicators.volume;
        const isUp =
          vCfg.colorMode === "prevClose"
            ? b.close >= (tailIdx > 0 ? cleanBars[tailIdx - 1].close : b.open)
            : b.close >= b.open;
        bag.volSeries.update({
          time: tailTime,
          value: b.volume,
          color: hexToRgba(isUp ? vCfg.upColor : "#e91e63", vCfg.opacity),
        });
        if (bag.volMaSeries && computed.volMa?.[tailIdx] != null) {
          bag.volMaSeries.update({ time: tailTime, value: computed.volMa[tailIdx]! });
        }
      }

      if (bag.rsiSeries && computed.rsiData && indicators.rsi.visible) {
        const rVal = computed.rsiData.rsi[tailIdx];
        if (rVal != null) bag.rsiSeries.update({ time: tailTime, value: rVal });
        if (bag.rsiMaSeries && computed.rsiData.ma[tailIdx] != null) {
          bag.rsiMaSeries.update({ time: tailTime, value: computed.rsiData.ma[tailIdx]! });
        }
        if (bag.rsiFillPrimitive) {
          const rCfg = indicators.rsi;
          bag.rsiFillPrimitive.setData(
            cleanBars
              .map((_, i) =>
                computed.rsiData!.rsi[i] != null
                  ? { time: chartTimes[i], upper: rCfg.upperLevel, lower: rCfg.lowerLevel }
                  : null,
              )
              .filter((x): x is { time: Time; upper: number; lower: number } => x !== null),
          );
        }
      }
    } else {
      // Full array refresh (e.g. cache stub replaced by full history)
      bag.candleSeries.setData(
        cleanBars.map((b, i) =>
          isCloseOnlyIndex
            ? { time: chartTimes[i], open: b.close, high: b.close, low: b.close, close: b.close }
            : { time: chartTimes[i], open: b.open, high: b.high, low: b.low, close: b.close },
        ),
      );
      bag.mainLineSeries.setData(cleanBars.map((b, i) => ({ time: chartTimes[i], value: b.close })));
      if (computed.bb) {
        bag.bbUpperSeries?.setData(
          cleanBars
            .map((_, i) => (computed.bb!.upper[i] != null ? { time: chartTimes[i], value: computed.bb!.upper[i]! } : null))
            .filter((x): x is { time: Time; value: number } => x !== null),
        );
        bag.bbLowerSeries?.setData(
          cleanBars
            .map((_, i) => (computed.bb!.lower[i] != null ? { time: chartTimes[i], value: computed.bb!.lower[i]! } : null))
            .filter((x): x is { time: Time; value: number } => x !== null),
        );
        bag.bbBasisSeries?.setData(
          cleanBars
            .map((_, i) => (computed.bb!.basis[i] != null ? { time: chartTimes[i], value: computed.bb!.basis[i]! } : null))
            .filter((x): x is { time: Time; value: number } => x !== null),
        );
        bag.bbFillPrimitive?.setData(
          cleanBars
            .map((_, i) => {
              const up = computed.bb!.upper[i];
              const lo = computed.bb!.lower[i];
              return up != null && lo != null ? { time: chartTimes[i], upper: up, lower: lo } : null;
            })
            .filter((x): x is { time: Time; upper: number; lower: number } => x !== null),
        );
      }
      for (const ma of computed.maArrays) {
        if (!ma.config.visible) continue;
        const entry = bag.maEntries.find((m) => m.id === ma.config.id);
        entry?.series.setData(
          cleanBars
            .map((_, i) => (ma.values[i] != null ? { time: chartTimes[i], value: ma.values[i]! } : null))
            .filter((x): x is { time: Time; value: number } => x !== null),
        );
      }
      if (bag.volSeries && indicators.volume.visible) {
        const vCfg = indicators.volume;
        bag.volSeries.setData(
          cleanBars.map((b, i) => {
            const isUp =
              vCfg.colorMode === "prevClose"
                ? b.close >= (i > 0 ? cleanBars[i - 1].close : b.open)
                : b.close >= b.open;
            return {
              time: chartTimes[i],
              value: b.volume,
              color: hexToRgba(isUp ? vCfg.upColor : "#e91e63", vCfg.opacity),
            };
          }),
        );
        if (bag.volMaSeries && computed.volMa) {
          bag.volMaSeries.setData(
            cleanBars
              .map((_, i) => (computed.volMa![i] != null ? { time: chartTimes[i], value: computed.volMa![i]! } : null))
              .filter((x): x is { time: Time; value: number } => x !== null),
          );
        }
      }
      if (bag.rsiSeries && computed.rsiData && indicators.rsi.visible) {
        bag.rsiSeries.setData(
          cleanBars
            .map((_, i) => (computed.rsiData!.rsi[i] != null ? { time: chartTimes[i], value: computed.rsiData!.rsi[i]! } : null))
            .filter((x): x is { time: Time; value: number } => x !== null),
        );
        bag.rsiMaSeries?.setData(
          cleanBars
            .map((_, i) => (computed.rsiData!.ma[i] != null ? { time: chartTimes[i], value: computed.rsiData!.ma[i]! } : null))
            .filter((x): x is { time: Time; value: number } => x !== null),
        );
        bag.rsiFillPrimitive?.setData(
          cleanBars
            .map((_, i) =>
              computed.rsiData!.rsi[i] != null
                ? { time: chartTimes[i], upper: indicators.rsi.upperLevel, lower: indicators.rsi.lowerLevel }
                : null,
            )
            .filter((x): x is { time: Time; upper: number; lower: number } => x !== null),
        );
      }
      const swappedDataset =
        firstKey !== bag.lastFirstTimeKey || Math.abs(cleanBars.length - prevLen) > 2;
      if (swappedDataset || (prevLen <= 15 && cleanBars.length > 25 && !userAdjustedRangeRef.current)) {
        userAdjustedRangeRef.current = false;
        savedLogicalRangeRef.current = null;
        applyInitialVisibleRange(chart, timeframe, cleanBars.length, container?.clientWidth);
      }
    }

    bag.lastCleanBars = cleanBars;
    bag.lastLen = cleanBars.length;
    bag.lastFirstTimeKey = firstKey;
    bag.lastTailTimeKey = tailKey;
  }, [cleanBars, chartTimes, computed, indicators, isCloseOnlyIndex, chartReady, symbol, timeframe]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    chart.panes()[0]?.priceScale("right")?.applyOptions({
      mode: logScale ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
    });
  }, [logScale, chartReady]);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    applyPaneProportions(chart, rsiHeightRatio);
    let raf2 = 0;
    const raf = requestAnimationFrame(() => {
      const syncH = () => {
        const currentPanes = chart.panes();
        const h0 = currentPanes[0]?.getHeight();
        if (typeof h0 === "number" && h0 > 0) {
          const nextRsi = Math.round(h0 + 6);
          setPaneOffsets((prev) => (prev.rsiTop === nextRsi ? prev : { rsiTop: nextRsi }));
        }
      };
      syncH();
      raf2 = requestAnimationFrame(syncH);
    });
    return () => {
      cancelAnimationFrame(raf);
      cancelAnimationFrame(raf2);
    };
  }, [rsiHeightRatio, chartReady]);

  const zoomStep = (factor: number) => {
    const chart = chartRef.current;
    if (!chart) return;
    const range = chart.timeScale().getVisibleLogicalRange();
    if (!range) return;
    const span = range.to - range.from;
    const nextSpan = Math.max(12, Math.min(cleanBars.length + 10, span * factor));
    const rightAnchor = range.to;
    chart.timeScale().setVisibleLogicalRange({
      from: rightAnchor - nextSpan,
      to: rightAnchor,
    });
  };

  const resetZoom = () => {
    const chart = chartRef.current;
    if (!chart) return;
    userAdjustedRangeRef.current = false;
    savedLogicalRangeRef.current = null;
    applyInitialVisibleRange(chart, timeframe, cleanBars.length, containerRef.current?.clientWidth);
    chart.panes()[0]?.priceScale("right")?.applyOptions({ autoScale: true });
    if (chart.panes().length > 1) {
      chart.panes()[1]?.priceScale("right")?.applyOptions({ autoScale: true });
    }
  };

  const toggleMaVisibility = (id: string) => {
    onUpdateIndicators({
      ...indicators,
      mas: indicators.mas.map((m) => (m.id === id ? { ...m, visible: !m.visible } : m)),
    });
  };

  return (
    <div
      className="tv-chart-stage chart-drawing-stage"
      ref={stageRef}
      data-pinned-index={pinnedIdx ?? ""}
      data-active-index={activeIdx}
    >
      {/* Main TradingView Canvas Host */}
      <div ref={containerRef} className="tv-chart-canvas" style={{ touchAction: "none" }} />
      <DrawingLayer
        symbol={symbol}
        timeframe={timeframe}
        chartTimes={chartTimes}
        chart={chartReady ? chartRef.current : null}
        candleSeries={chartReady ? candleSeriesRef.current : null}
        stage={stageRef.current}
        ready={chartReady}
        deselectSignal={drawingDeselectSignal}
        onToolModeChange={handleDrawingToolModeChange}
        onDrawingInteraction={handleDrawingInteraction}
      />

      {/* Top-Left Legend Overlay: OHLC + Active Price Indicators (Pane 0) */}
      <div className="tv-legend-stack" style={{ pointerEvents: "none" }}>
        <div className="tv-legend-title">
          {symbol} · {timeframe} · PSX
          {pinnedIdx !== null && cleanBars[pinnedIdx] && (
            <button
              type="button"
              className="tv-pinned-badge"
              style={{ pointerEvents: "auto", marginLeft: 8 }}
              onClick={() => setPinnedIdx(null)}
              title="Clear selected candle (Esc)"
            >
              Selected {cleanBars[pinnedIdx].timestamp.slice(0, 10)} ×
            </button>
          )}
        </div>
        {activeReadout && (
          <div className="tv-ohlc-bar">
            {isCloseOnlyIndex && activeReadout.open === activeReadout.high && activeReadout.high === activeReadout.low && activeReadout.low === activeReadout.close ? (
              <>
                <span className="tv-ohlc-item">
                  Close <span className={`tv-ohlc-num ${activeReadout.change >= 0 ? "tv-up" : "tv-down"}`}>{activeReadout.close.toFixed(2)}</span>
                </span>
                <span className="tv-data-note">Index feed has closes only.</span>
              </>
            ) : (
              <>
                <span className="tv-ohlc-item">
                  O<span className={`tv-ohlc-num ${activeReadout.close >= activeReadout.open ? "tv-up" : "tv-down"}`}>{activeReadout.open.toFixed(2)}</span>
                </span>
                <span className="tv-ohlc-item">
                  H<span className={`tv-ohlc-num ${activeReadout.close >= activeReadout.open ? "tv-up" : "tv-down"}`}>{activeReadout.high.toFixed(2)}</span>
                </span>
                <span className="tv-ohlc-item">
                  L<span className={`tv-ohlc-num ${activeReadout.close >= activeReadout.open ? "tv-up" : "tv-down"}`}>{activeReadout.low.toFixed(2)}</span>
                </span>
                <span className="tv-ohlc-item">
                  C<span className={`tv-ohlc-num ${activeReadout.close >= activeReadout.open ? "tv-up" : "tv-down"}`}>{activeReadout.close.toFixed(2)}</span>
                </span>
              </>
            )}
            <span className={`tv-ohlc-num ${activeReadout.change >= 0 ? "tv-up" : "tv-down"}`}>
              {activeReadout.change >= 0 ? "+" : ""}
              {activeReadout.change.toFixed(2)} ({activeReadout.changePct >= 0 ? "+" : ""}
              {activeReadout.changePct.toFixed(2)}%)
            </span>
          </div>
        )}

        {/* Volume Legend Row */}
        {indicators.volume.enabled && !isCloseOnlyIndex && (
          <div className={`tv-legend-pill ${!indicators.volume.visible ? "muted" : ""}`}>
            <button
              type="button"
              className="tv-legend-label"
              onClick={() => onOpenSettings({ kind: "volume" })}
              title="Click to open Volume settings"
            >
              <span>Vol</span>
              {activeReadout && (
                <span
                  className={`tv-legend-val ${
                    activeReadout.close >= activeReadout.open ? "tv-up" : "tv-down"
                  }`}
                >
                  {formatCompactVolume(activeReadout.volume)}
                </span>
              )}
            </button>
            <div className="tv-legend-tools">
              <button
                type="button"
                title={indicators.volume.visible ? "Hide" : "Show"}
                onClick={() =>
                  onUpdateIndicators({
                    ...indicators,
                    volume: { ...indicators.volume, visible: !indicators.volume.visible },
                  })
                }
              >
                {indicators.volume.visible ? <Eye size={12} /> : <EyeOff size={12} />}
              </button>
              <button type="button" title="Settings" onClick={() => onOpenSettings({ kind: "volume" })}>
                <Settings size={12} />
              </button>
              <button type="button" title="Remove" onClick={() => onToggleIndicator("volume", false)}>
                <X size={12} />
              </button>
            </div>
          </div>
        )}

        {/* Active Moving Averages */}
        {computed.maArrays.map(({ config, values }) => {
          const val = activeIdx >= 0 ? values[activeIdx] : null;
          return (
            <div key={config.id} className={`tv-legend-pill ${!config.visible ? "muted" : ""}`}>
              <button
                type="button"
                className="tv-legend-label"
                onClick={() => onOpenSettings({ kind: "ma", id: config.id })}
                title="Click to open settings"
              >
                <span
                  className="tv-legend-line"
                  style={{ backgroundColor: config.color, height: "1px" }}
                />
                <span>
                  {config.type} {config.length} {config.source}
                </span>
                {val != null && (
                  <span className="tv-legend-val" style={{ color: config.color }}>
                    {val.toFixed(2)}
                  </span>
                )}
              </button>
              <div className="tv-legend-tools">
                <button
                  type="button"
                  title={config.visible ? "Hide" : "Show"}
                  onClick={() => toggleMaVisibility(config.id)}
                >
                  {config.visible ? <Eye size={12} /> : <EyeOff size={12} />}
                </button>
                <button
                  type="button"
                  title="Settings"
                  onClick={() => onOpenSettings({ kind: "ma", id: config.id })}
                >
                  <Settings size={12} />
                </button>
                <button type="button" title="Remove" onClick={() => onRemoveMa(config.id)}>
                  <X size={12} />
                </button>
              </div>
            </div>
          );
        })}

        {/* Active Bollinger Bands */}
        {indicators.bollinger.enabled && computed.bb && (
          <div className={`tv-legend-pill ${!indicators.bollinger.visible ? "muted" : ""}`}>
            <button
              type="button"
              className="tv-legend-label"
              onClick={() => onOpenSettings({ kind: "bollinger" })}
              title="Click to open Bollinger Bands settings"
            >
              <span className="tv-legend-line" style={{ backgroundColor: indicators.bollinger.basisColor, height: "1px" }} />
              <span>
                BB {indicators.bollinger.length} {indicators.bollinger.source} {indicators.bollinger.stdDev}
              </span>
              {activeIdx >= 0 && computed.bb.upper[activeIdx] != null && (
                <>
                  <span className="tv-legend-val" style={{ color: indicators.bollinger.basisColor }}>
                    {computed.bb.basis[activeIdx]?.toFixed(2) ?? "—"}
                  </span>
                  <span className="tv-legend-val" style={{ color: indicators.bollinger.upperColor || indicators.bollinger.bandColor }}>
                    {computed.bb.upper[activeIdx]!.toFixed(2)}
                  </span>
                  <span className="tv-legend-val" style={{ color: indicators.bollinger.lowerColor || indicators.bollinger.bandColor }}>
                    {computed.bb.lower[activeIdx]!.toFixed(2)}
                  </span>
                </>
              )}
            </button>
            <div className="tv-legend-tools">
              <button
                type="button"
                title={indicators.bollinger.visible ? "Hide" : "Show"}
                onClick={() =>
                  onUpdateIndicators({
                    ...indicators,
                    bollinger: { ...indicators.bollinger, visible: !indicators.bollinger.visible },
                  })
                }
              >
                {indicators.bollinger.visible ? <Eye size={12} /> : <EyeOff size={12} />}
              </button>
              <button type="button" title="Settings" onClick={() => onOpenSettings({ kind: "bollinger" })}>
                <Settings size={12} />
              </button>
              <button type="button" title="Remove" onClick={() => onToggleIndicator("bollinger", false)}>
                <X size={12} />
              </button>
            </div>
          </div>
        )}
      </div>

      {/* RSI Pane Legend Overlay */}
      {indicators.rsi.enabled && computed.rsiData && (
        <div className="tv-subpane-legend" style={{ top: `${paneOffsets.rsiTop}px` }}>
          <div className={`tv-legend-pill ${!indicators.rsi.visible ? "muted" : ""}`}>
            <button
              type="button"
              className="tv-legend-label"
              onClick={() => onOpenSettings({ kind: "rsi" })}
              title="Click to open RSI settings"
            >
              <span
                className="tv-legend-line"
                style={{
                  backgroundColor: indicators.rsi.color,
                  height: "1px",
                }}
              />
              <span>
                RSI {indicators.rsi.length} {indicators.rsi.source}
              </span>
              {activeIdx >= 0 && computed.rsiData.rsi[activeIdx] != null && (
                <span className="tv-legend-val" style={{ color: indicators.rsi.color }}>
                  {computed.rsiData.rsi[activeIdx]!.toFixed(2)}
                </span>
              )}
            </button>
            <div className="tv-legend-tools">
              <button
                type="button"
                title={indicators.rsi.visible ? "Hide" : "Show"}
                onClick={() =>
                  onUpdateIndicators({
                    ...indicators,
                    rsi: { ...indicators.rsi, visible: !indicators.rsi.visible },
                  })
                }
              >
                {indicators.rsi.visible ? <Eye size={12} /> : <EyeOff size={12} />}
              </button>
              <button type="button" title="Settings" onClick={() => onOpenSettings({ kind: "rsi" })}>
                <Settings size={12} />
              </button>
              <button type="button" title="Remove" onClick={() => onToggleIndicator("rsi", false)}>
                <X size={12} />
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Subtle Floating TradingView Bottom Zoom Controls */}
      <div className="tv-zoom-controls">
        <button type="button" onClick={() => zoomStep(1.25)} title="Zoom Out">
          <ZoomOut size={13} />
        </button>
        <button type="button" onClick={() => zoomStep(0.8)} title="Zoom In">
          <ZoomIn size={13} />
        </button>
        <button type="button" onClick={resetZoom} title="Reset Chart View">
          <RotateCcw size={13} />
        </button>
        <button
          type="button"
          onClick={() => onToggleFocus?.()}
          title={onToggleFocus ? "Toggle Fullscreen" : "Fit All Loaded History"}
        >
          <Maximize2 size={13} />
        </button>
        {onResetLayout && (
          <button
            type="button"
            onClick={onResetLayout}
            title="Reset layout"
            aria-label="Reset layout"
          >
            <LayoutGrid size={13} />
          </button>
        )}
      </div>
    </div>
  );
}
