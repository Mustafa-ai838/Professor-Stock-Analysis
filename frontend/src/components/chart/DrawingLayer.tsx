import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import type { IChartApi, ISeriesApi, Time } from "lightweight-charts";
import {
  chartDrawingsApi,
  type ChartDrawing,
  type ChartDrawingDocument,
  type DrawingPoint,
  type DrawingTool,
} from "../../services/chartDrawings";
import { DrawingToolbar } from "./DrawingToolbar";
import { TextToolbar, type ResolvedTextStyle, type TextStyle } from "./TextToolbar";

type StyledDrawing = ChartDrawing & Partial<ResolvedTextStyle>;
import { formatSaveErrorReason, saveWithRetry } from "../../services/persistence";
import "./drawingTools.css";

interface DrawingLayerProps {
  symbol: string;
  timeframe: string;
  chartTimes: Time[];
  chart: IChartApi | null;
  candleSeries: ISeriesApi<"Candlestick", Time> | null;
  stage: HTMLDivElement | null;
  ready: boolean;
}

interface DragState {
  id: string;
  pointIndex: number | null;
  initial: DrawingPoint;
  original: ChartDrawing;
}

const initialDocument: ChartDrawingDocument = { drawings: [], hidden: false, updated_at: null };
const fibLevels = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];

function timeKey(time: Time): string {
  return typeof time === "object" ? JSON.stringify(time) : String(time);
}

function pointIndex(point: DrawingPoint, chartTimes: Time[]): number {
  return chartTimes.findIndex((time) => timeKey(time) === timeKey(point.time as Time));
}

function formatPrice(price: number): string {
  return price.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function timeMilliseconds(time: DrawingPoint["time"]): number {
  if (typeof time === "number") return time * 1000;
  if (typeof time === "string") return Date.parse(time);
  return Date.UTC(time.year, time.month - 1, time.day);
}

function makeDrawing(
  tool: Exclude<DrawingTool, "cursor" | "eraser">,
  symbol: string,
  timeframe: string,
  points: DrawingPoint[],
  color: string,
  width: number,
  text?: string,
  extra?: TextStyle,
): ChartDrawing {
  return {
    id: `${symbol}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    tool,
    timeframe,
    points,
    color,
    width,
    ...(text ? { text } : {}),
    ...extra,
  };
}

function wrapText(text: string, fontSize: number, maxWidth: number): string[] {
  const words = text.split(/\s+/);
  const lines: string[] = [];
  let current = "";
  const charWidth = fontSize * 0.58;
  const maxChars = Math.max(8, Math.floor(maxWidth / charWidth));
  for (const word of words) {
    const trial = current ? `${current} ${word}` : word;
    if (trial.length > maxChars && current.length > 0) {
      lines.push(current);
      current = word;
    } else {
      current = trial;
    }
  }
  if (current) lines.push(current);
  return lines;
}

export function DrawingLayer({
  symbol,
  timeframe,
  chartTimes,
  chart,
  candleSeries,
  stage,
  ready,
}: DrawingLayerProps) {
  const [document, setDocument] = useState<ChartDrawingDocument>(initialDocument);
  const [tool, setTool] = useState<DrawingTool>("cursor");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [pendingPoint, setPendingPoint] = useState<DrawingPoint | null>(null);
  const [renderRevision, setRenderRevision] = useState(0);
  const [textPanelOpen, setTextPanelOpen] = useState(false);
  const [textAdvanced, setTextAdvanced] = useState(false);
  const [textSettings, setTextSettings] = useState<ResolvedTextStyle & { text: string; color: string }>({
    text: "",
    color: "#2962ff",
    fontSize: 14,
    opacity: 1,
    bold: false,
    italic: false,
    align: "left",
    anchor: "middle",
    locked: false,
    background: null,
    backgroundOpacity: 0.5,
    border: null,
    borderWidth: 1,
    wrap: false,
    template: "default",
  });
  const [paneHeight, setPaneHeight] = useState(0);
  const [documentLoaded, setDocumentLoaded] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [undoAvailable, setUndoAvailable] = useState(false);
  const undoStack = useRef<ChartDrawingDocument[]>([]);
  const dragState = useRef<DragState | null>(null);
  const loadedSymbol = useRef<string | null>(null);
  const loadedRef = useRef(false);
  const documentRef = useRef(document);
  documentRef.current = document;
  const selectedColor = document.drawings.find((drawing) => drawing.id === selectedId)?.color ?? "#2962ff";
  const selectedWidth = document.drawings.find((drawing) => drawing.id === selectedId)?.width ?? 2;

  const remember = useCallback(() => {
    undoStack.current.push(structuredClone(documentRef.current));
    if (undoStack.current.length > 100) undoStack.current.shift();
    setUndoAvailable(true);
  }, []);

  const updateDocument = useCallback((update: (current: ChartDrawingDocument) => ChartDrawingDocument, saveUndo = true) => {
    if (saveUndo) remember();
    setDocument((current) => {
      const next = update(current);
      documentRef.current = next;
      return next;
    });
  }, [remember]);

  useEffect(() => {
    let active = true;
    loadedRef.current = false;
    loadedSymbol.current = null;
    setDocumentLoaded(false);
    setDocument(initialDocument);
    setSelectedId(null);
    setPendingPoint(null);
    setSaveError("");
    undoStack.current = [];
    setUndoAvailable(false);
    if (!ready) return;
    void chartDrawingsApi.load(symbol)
      .then((loaded) => {
        if (!active) return;
        const next = { drawings: loaded.drawings ?? [], hidden: Boolean(loaded.hidden), updated_at: loaded.updated_at };
        setDocument(next);
        documentRef.current = next;
        loadedSymbol.current = symbol;
        loadedRef.current = true;
        setDocumentLoaded(true);
      })
      .catch((error: unknown) => {
        if (!active) return;
        setSaveError(error instanceof Error ? error.message : "Could not load chart drawings.");
      });
    return () => {
      active = false;
      loadedRef.current = false;
    };
  }, [symbol, ready]);

  useEffect(() => {
    if (!ready || !loadedRef.current || loadedSymbol.current !== symbol) return;
    const timer = window.setTimeout(() => {
      void saveWithRetry(
        `chart drawings ${symbol}`,
        () => chartDrawingsApi.save(symbol, document),
      )
        .then((saved) => {
          setSaveError("");
          setDocument((current) => ({ ...current, updated_at: saved.updated_at }));
        })
        .catch((error: unknown) => {
          setSaveError(`Save failed: ${formatSaveErrorReason(error)}`);
        });
    }, 450);
    return () => window.clearTimeout(timer);
  }, [document.drawings, document.hidden, ready, symbol]);

  useEffect(() => {
    if (!chart || !stage) return;
    const update = () => {
      const height = Math.round(chart.panes()[0]?.getHeight() ?? 0);
      setPaneHeight((previous) => previous === height ? previous : height);
      setRenderRevision((previous) => previous + 1);
    };
    chart.timeScale().subscribeVisibleLogicalRangeChange(update);
    const resizeObserver = new ResizeObserver(update);
    resizeObserver.observe(stage);
    update();
    return () => {
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(update);
      resizeObserver.disconnect();
    };
  }, [chart, stage]);

  const selected = document.drawings.find((drawing) => drawing.id === selectedId) ?? null;
  const hiddenOnTimeframe = document.drawings.filter((drawing) => drawing.timeframe !== timeframe).length;

  const rendered = useMemo(() => {
    void renderRevision;
    if (!chart || !candleSeries || document.hidden) return [];
    return document.drawings
      .filter((drawing) => drawing.timeframe === timeframe)
      .map((drawing) => {
        const points = drawing.points.map((point) => ({
          x: chart.timeScale().timeToCoordinate(point.time as Time),
          y: candleSeries.priceToCoordinate(point.price),
          point,
        }));
        return { drawing, points };
      })
      .filter(({ points }) => points.every((point) => point.x !== null && point.y !== null));
  }, [chart, candleSeries, document.drawings, document.hidden, renderRevision, timeframe]);

  const eventPoint = (event: PointerEvent<SVGElement>): { point: DrawingPoint; index: number } | null => {
    if (!chart || !candleSeries || !stage || event.pointerType === "touch") return null;
    const rect = stage.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    if (y < 0 || y > paneHeight) return null;
    const logical = chart.timeScale().coordinateToLogical(x);
    const price = candleSeries.coordinateToPrice(y);
    if (logical === null || price === null) return null;
    const index = Math.round(logical);
    const time = chartTimes[index];
    if (index < 0 || index >= chartTimes.length || time === undefined) return null;
    return { point: { time: time as DrawingPoint["time"], price }, index };
  };

  const handleCanvasPointerDown = (event: PointerEvent<SVGSVGElement>) => {
    if (!documentLoaded || event.pointerType === "touch") return;
    const currentPoint = eventPoint(event);
    if (!currentPoint) return;
    if (tool === "cursor") {
      setSelectedId(null);
      return;
    }
    if (tool === "eraser") {
      setSelectedId(null);
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    if (tool === "text") {
      setPendingPoint(currentPoint.point);
      return;
    }
    if (tool === "horizontal" || tool === "vertical") {
      const drawing = makeDrawing(tool, symbol, timeframe, [currentPoint.point], selectedColor, selectedWidth);
      updateDocument((current) => ({ ...current, drawings: [...current.drawings, drawing] }));
      setSelectedId(drawing.id);
      setTool("cursor");
      return;
    }
    if (!pendingPoint) {
      setPendingPoint(currentPoint.point);
      return;
    }
    const drawing = makeDrawing(tool, symbol, timeframe, [pendingPoint, currentPoint.point], selectedColor, selectedWidth);
    updateDocument((current) => ({ ...current, drawings: [...current.drawings, drawing] }));
    setSelectedId(drawing.id);
    setPendingPoint(null);
    setTool("cursor");
  };

  const startDrag = (
    event: PointerEvent<SVGElement>,
    drawing: StyledDrawing,
    pointIndexToMove: number | null,
  ) => {
    if (!documentLoaded || event.pointerType === "touch") return;
    event.preventDefault();
    event.stopPropagation();
    if (tool === "eraser") {
      updateDocument((current) => ({ ...current, drawings: current.drawings.filter((item) => item.id !== drawing.id) }));
      setSelectedId(null);
      setTool("cursor");
      return;
    }
    if (drawing.locked) return;
    if (tool !== "cursor") return;
    const currentPoint = eventPoint(event);
    if (!currentPoint) return;
    setSelectedId(drawing.id);
    remember();
    dragState.current = {
      id: drawing.id,
      pointIndex: pointIndexToMove,
      initial: currentPoint.point,
      original: structuredClone(drawing),
    };
    event.currentTarget.ownerSVGElement?.setPointerCapture(event.pointerId);
  };

  const handlePointerMove = (event: PointerEvent<SVGSVGElement>) => {
    const drag = dragState.current;
    if (!drag) return;
    const nextPoint = eventPoint(event);
    if (!nextPoint) return;
    const deltaPrice = nextPoint.point.price - drag.initial.price;
    const deltaIndex = nextPoint.index - (pointIndex(drag.initial, chartTimes));
    const movedPoints = drag.original.points.map((point, index) => {
      if (drag.pointIndex !== null && drag.pointIndex !== index) return point;
      if (drag.pointIndex !== null) return nextPoint.point;
      const originalIndex = pointIndex(point, chartTimes);
      const time = chartTimes[Math.max(0, Math.min(chartTimes.length - 1, originalIndex + deltaIndex))];
      return time === undefined ? point : { time: time as DrawingPoint["time"], price: point.price + deltaPrice };
    });
    updateDocument(
      (current) => ({
        ...current,
        drawings: current.drawings.map((item) => item.id === drag.id ? { ...item, points: movedPoints } : item),
      }),
      false,
    );
  };

  const handlePointerUp = () => {
    dragState.current = null;
  };

  const undo = () => {
    const previous = undoStack.current.pop();
    if (!previous) return;
    setDocument(previous);
    documentRef.current = previous;
    setUndoAvailable(undoStack.current.length > 0);
    setSelectedId(null);
  };

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target;
      if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return;
      if (event.key === "Escape") {
        event.preventDefault();
        setTool("cursor");
        setPendingPoint(null);
        setTextPanelOpen(false);
        return;
      }
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
        event.preventDefault();
        undo();
      } else if ((event.key === "Delete" || event.key === "Backspace") && selectedId) {
        updateDocument((current) => ({ ...current, drawings: current.drawings.filter((drawing) => drawing.id !== selectedId) }));
        setSelectedId(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedId, updateDocument]);

  // Safety reset: whenever the tool changes away from "text",
  // close the text panel and clear any pending point so the
  // text tool never stays stuck after use.
  useEffect(() => {
    if (tool !== "text") {
      setTextPanelOpen(false);
      setPendingPoint(null);
    }
  }, [tool]);

  const updateSelected = (changes: Partial<ChartDrawing>) => {
    if (!selectedId) return;
    updateDocument((current) => ({
      ...current,
      drawings: current.drawings.map((drawing) => drawing.id === selectedId ? { ...drawing, ...changes } : drawing),
    }));
  };

  const deleteAll = () => {
    if (!document.drawings.length || !window.confirm("Delete all chart drawings for this stock?")) return;
    updateDocument((current) => ({ ...current, drawings: [] }));
    setSelectedId(null);
    setPendingPoint(null);
  };

  const defaultTextPoint = (): DrawingPoint => {
    if (!chart || chartTimes.length === 0) {
      return { time: String(Date.now()), price: 0 };
    }
    const range = chart.timeScale().getVisibleLogicalRange();
    const last = chartTimes.length - 1;
    const from = range ? Math.max(0, Math.floor(range.from)) : 0;
    const to = range ? Math.min(last, Math.ceil(range.to)) : last;
    const index = Math.max(0, Math.min(last, Math.round((from + to) / 2)));
    const time = chartTimes[index];
    return { time, price: 0 };
  };

  const confirmText = () => {
    const value = textSettings.text.trim();
    if (!value) {
      cancelText();
      return;
    }
    const point = pendingPoint ?? defaultTextPoint();
    const { text, color, ...style } = textSettings;
    const drawing = makeDrawing("text", symbol, timeframe, [point], color, selectedWidth, value, style);
    updateDocument((current) => ({ ...current, drawings: [...current.drawings, drawing] }));
    setSelectedId(drawing.id);
    setTool("cursor");
    setTextPanelOpen(false);
    setPendingPoint(null);
  };

  const cancelText = () => {
    setTool("cursor");
    setTextPanelOpen(false);
    setPendingPoint(null);
  };

  return (
    <>
      <DrawingToolbar
        tool={tool}
        selectedColor={selectedColor}
        selectedWidth={selectedWidth}
        hasSelection={Boolean(selected)}
        disabled={!documentLoaded}
        hidden={document.hidden}
        undoAvailable={undoAvailable}
        hiddenOnTimeframe={hiddenOnTimeframe}
        onToolChange={(nextTool) => {
          setPendingPoint(null);
          setTextPanelOpen(false);
          setTool(nextTool === tool ? "cursor" : nextTool);
          if (nextTool === "text" && nextTool !== tool) setTextPanelOpen(true);
        }}
        onColorChange={(color) => updateSelected({ color })}
        onWidthChange={(width) => updateSelected({ width })}
        onUndo={undo}
        onToggleHidden={() => updateDocument((current) => ({ ...current, hidden: !current.hidden }))}
        onDeleteAll={deleteAll}
      />
      {tool === "text" && textPanelOpen && (
        <div className="chart-text-panel" role="dialog" aria-modal="true" aria-label="Text note settings">
          <TextToolbar
            text={textSettings.text}
            fontSize={textSettings.fontSize}
            color={textSettings.color}
            opacity={textSettings.opacity}
            bold={textSettings.bold}
            italic={textSettings.italic}
            align={textSettings.align}
            anchor={textSettings.anchor}
            locked={textSettings.locked}
            background={textSettings.background}
            backgroundOpacity={textSettings.backgroundOpacity}
            border={textSettings.border}
            borderWidth={textSettings.borderWidth}
            wrap={textSettings.wrap}
            template={textSettings.template}
            advanced={textAdvanced}
            onToggleAdvanced={() => setTextAdvanced((previous) => !previous)}
            onChange={(patch) =>
              setTextSettings((current: ResolvedTextStyle & { text: string; color: string }) => ({ ...current, ...patch }))
            }
            onOk={confirmText}
            onCancel={cancelText}
          />
        </div>
      )}
      {saveError && <div className="chart-drawing-timeframe-note" role="alert">{saveError}</div>}
      {pendingPoint && tool !== "text" && <div className="chart-drawing-timeframe-note">Click a second point to finish the drawing.</div>}
      <svg
        className={`chart-drawing-overlay ${tool !== "cursor" && tool !== "eraser" ? "is-drawing" : ""}`}
        aria-label="Price chart drawings"
        onPointerDown={handleCanvasPointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
      >
        <defs>
          <clipPath id="drawing-price-pane">
            <rect x="0" y="0" width="100%" height={paneHeight} />
          </clipPath>
          <marker id="chart-drawing-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto" markerUnits="strokeWidth">
            <path d="M0,0 L8,4 L0,8 Z" fill="context-stroke" />
          </marker>
        </defs>
        <g clipPath="url(#drawing-price-pane)">
          {tool !== "cursor" && tool !== "eraser" && (
            <rect
              x="0"
              y="0"
              width="100%"
              height={paneHeight}
              fill="transparent"
              pointerEvents="all"
            />
          )}
          {rendered.map(({ drawing, points }) => {
            const first = points[0];
            const second = points[1] ?? first;
            if (!first || !second || first.x === null || first.y === null || second.x === null || second.y === null) return null;
            const isSelected = selectedId === drawing.id;
            const common = {
              stroke: drawing.color,
              strokeWidth: drawing.width,
              className: `chart-drawing-item ${isSelected ? "selected" : ""}`,
              onPointerDown: (event: PointerEvent<SVGElement>) => startDrag(event, drawing, null),
            };
            const coordinates = points.map((point) => ({ x: point.x as number, y: point.y as number }));
            const x1 = first.x;
            const y1 = first.y;
            const x2 = second.x;
            const y2 = second.y;
            let shape = null;
            if (drawing.tool === "trendline" || drawing.tool === "measure") {
              shape = <line {...common} x1={x1} y1={y1} x2={x2} y2={y2} />;
            } else if (drawing.tool === "arrow") {
              shape = <line {...common} x1={x1} y1={y1} x2={x2} y2={y2} markerEnd="url(#chart-drawing-arrow)" />;
            } else if (drawing.tool === "horizontal") {
              shape = <line {...common} x1="0" y1={y1} x2="100%" y2={y1} />;
            } else if (drawing.tool === "vertical") {
              shape = <line {...common} x1={x1} y1="0" x2={x1} y2={paneHeight} />;
            } else if (drawing.tool === "rectangle") {
              shape = <rect {...common} x={Math.min(x1, x2)} y={Math.min(y1, y2)} width={Math.abs(x2 - x1)} height={Math.abs(y2 - y1)} />;
            } else if (drawing.tool === "text") {
              const styled = drawing as StyledDrawing;
              const tStyle = {
                fontSize: styled.fontSize ?? 14,
                opacity: styled.opacity ?? 1,
                bold: styled.bold ?? false,
                italic: styled.italic ?? false,
                align: styled.align ?? "left",
                anchor: styled.anchor ?? "middle",
                locked: styled.locked ?? false,
                background: styled.background ?? null,
                backgroundOpacity: styled.backgroundOpacity ?? 0.5,
                border: styled.border ?? null,
                borderWidth: styled.borderWidth ?? 1,
                wrap: styled.wrap ?? false,
              };
              const textLines = tStyle.wrap ? wrapText(drawing.text ?? "", tStyle.fontSize, 260) : [(drawing.text ?? "")];
              const lineHeight = tStyle.fontSize * 1.25;
              const blockHeight = textLines.length * lineHeight;
              const dy =
                tStyle.anchor === "top"
                  ? lineHeight * 0.35
                  : tStyle.anchor === "bottom"
                    ? -blockHeight + lineHeight * 0.35
                    : -blockHeight / 2 + lineHeight * 0.35;
              const pad = 6;
              const charWidth = tStyle.fontSize * 0.58;
              const bWidth = Math.max(...textLines.map((line) => line.length)) * charWidth + pad * 2;
              let bx = x1 - pad;
              if (tStyle.align === "center") bx = x1 - bWidth / 2;
              if (tStyle.align === "right") bx = x1 - bWidth + pad;
              const textAnchor = tStyle.align === "center" ? "middle" : tStyle.align === "right" ? "end" : "start";
              shape = (
                <g
                  className={`chart-drawing-item ${isSelected ? "selected" : ""}`}
                  onPointerDown={(event: PointerEvent<SVGElement>) => startDrag(event, drawing, null)}
                  style={{ opacity: tStyle.opacity }}
                >
                  {tStyle.background && (
                    <rect
                      x={bx}
                      y={y1 + dy - pad}
                      width={bWidth}
                      height={blockHeight + pad * 2}
                      fill={tStyle.background}
                      fillOpacity={tStyle.backgroundOpacity}
                      stroke={tStyle.border ?? "none"}
                      strokeWidth={tStyle.borderWidth}
                      pointerEvents="none"
                    />
                  )}
                  <text
                    x={x1}
                    y={y1 + dy}
                    textAnchor={textAnchor}
                    fontSize={tStyle.fontSize}
                    fill={drawing.color}
                    fillOpacity={tStyle.opacity}
                    fontWeight={tStyle.bold ? 700 : 400}
                    fontStyle={tStyle.italic ? "italic" : "normal"}
                    pointerEvents="none"
                    dominantBaseline="alphabetic"
                  >
                    {textLines.map((line, index) => (
                      <tspan key={index} x={x1} dy={index === 0 ? 0 : lineHeight} textAnchor={textAnchor}>
                        {line}
                      </tspan>
                    ))}
                  </text>
                </g>
              );
            } else if (drawing.tool === "fibonacci") {
              shape = (
                <g>
                  {fibLevels.map((level) => {
                    const price = drawing.points[0].price + (drawing.points[1].price - drawing.points[0].price) * level;
                    const y = candleSeries?.priceToCoordinate(price);
                    return y === null || y === undefined ? null : (
                      <g key={level}>
                        <line {...common} x1={x1} y1={y} x2={x2} y2={y} />
                        <text className="fib-label" x={Math.max(x1, x2) + 5} y={y - 2}>{level.toFixed(3)} · {formatPrice(price)}</text>
                      </g>
                    );
                  })}
                </g>
              );
            }
            const measureLabel = drawing.tool === "measure"
              ? (() => {
                  const barsApart = Math.abs(pointIndex(drawing.points[1], chartTimes) - pointIndex(drawing.points[0], chartTimes));
                  const priceDelta = drawing.points[1].price - drawing.points[0].price;
                  const percent = drawing.points[0].price ? (priceDelta / drawing.points[0].price) * 100 : 0;
                  const startTime = timeMilliseconds(drawing.points[0].time);
                  const endTime = timeMilliseconds(drawing.points[1].time);
                  const daysApart = Number.isFinite(startTime) && Number.isFinite(endTime)
                    ? Math.round(Math.abs(endTime - startTime) / 86_400_000)
                    : barsApart;
                  return `${percent >= 0 ? "+" : ""}${percent.toFixed(2)}% · ${priceDelta >= 0 ? "+" : ""}${formatPrice(priceDelta)} · ${barsApart} bars / ${daysApart} days`;
                })()
              : null;
            return (
              <g key={drawing.id}>
                {shape}
                {drawing.tool === "measure" && measureLabel && <text x={(x1 + x2) / 2 + 5} y={(y1 + y2) / 2 - 7}>{measureLabel}</text>}
                {isSelected && coordinates.map((point, index) => (
                  <circle
                    key={index}
                    className="chart-drawing-handle"
                    cx={point.x}
                    cy={point.y}
                    r="5"
                    onPointerDown={(event) => startDrag(event, drawing, index)}
                  />
                ))}
              </g>
            );
          })}
        </g>
      </svg>
    </>
  );
}
