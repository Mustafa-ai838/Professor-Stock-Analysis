import {
  ArrowUpRight,
  Eye,
  EyeOff,
  Eraser,
  GitBranch,
  Minus,
  MousePointer2,
  MoveVertical,
  Ruler,
  Square,
  Trash2,
  TrendingUp,
  Type,
  Undo2,
} from "lucide-react";
import type { DrawingTool } from "../../services/chartDrawings";

interface DrawingToolbarProps {
  tool: DrawingTool;
  selectedColor: string;
  selectedWidth: number;
  hasSelection: boolean;
  disabled: boolean;
  hidden: boolean;
  undoAvailable: boolean;
  hiddenOnTimeframe: number;
  onToolChange: (tool: DrawingTool) => void;
  onColorChange: (color: string) => void;
  onWidthChange: (width: number) => void;
  onUndo: () => void;
  onToggleHidden: () => void;
  onDeleteAll: () => void;
}

const tools: Array<{ id: DrawingTool; label: string; icon: typeof MousePointer2 }> = [
  { id: "cursor", label: "Cursor", icon: MousePointer2 },
  { id: "trendline", label: "Trend line", icon: TrendingUp },
  { id: "horizontal", label: "Horizontal line", icon: Minus },
  { id: "vertical", label: "Vertical line", icon: MoveVertical },
  { id: "rectangle", label: "Rectangle", icon: Square },
  { id: "arrow", label: "Arrow", icon: ArrowUpRight },
  { id: "fibonacci", label: "Fibonacci retracement", icon: GitBranch },
  { id: "measure", label: "Measure tool", icon: Ruler },
  { id: "text", label: "Text note", icon: Type },
  { id: "eraser", label: "Eraser", icon: Eraser },
];

export function DrawingToolbar({
  tool,
  selectedColor,
  selectedWidth,
  hasSelection,
  disabled,
  hidden,
  undoAvailable,
  hiddenOnTimeframe,
  onToolChange,
  onColorChange,
  onWidthChange,
  onUndo,
  onToggleHidden,
  onDeleteAll,
}: DrawingToolbarProps) {
  return (
    <>
      <div className="chart-drawing-toolbar" role="toolbar" aria-label="Chart drawing tools">
        {tools.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            className={tool === id ? "active" : ""}
            disabled={disabled}
            title={label}
            aria-label={label}
            onClick={() => onToolChange(id)}
          >
            <Icon size={17} strokeWidth={1.7} />
          </button>
        ))}
        <div className="chart-drawing-separator" />
        <button type="button" title="Undo drawing (Ctrl+Z)" aria-label="Undo drawing" disabled={disabled || !undoAvailable} onClick={onUndo}>
          <Undo2 size={16} />
        </button>
        <button type="button" title={hidden ? "Show all drawings" : "Hide all drawings"} aria-label={hidden ? "Show all drawings" : "Hide all drawings"} disabled={disabled} onClick={onToggleHidden}>
          {hidden ? <EyeOff size={16} /> : <Eye size={16} />}
        </button>
        <button type="button" title="Delete all drawings" aria-label="Delete all drawings" disabled={disabled} onClick={onDeleteAll}>
          <Trash2 size={16} />
        </button>
        {hasSelection && (
          <div className="chart-drawing-style" title="Selected drawing style">
            <input type="color" aria-label="Drawing colour" value={selectedColor} onChange={(event) => onColorChange(event.target.value)} />
            <select aria-label="Drawing thickness" value={selectedWidth} onChange={(event) => onWidthChange(Number(event.target.value))}>
              <option value={1}>1 px</option>
              <option value={2}>2 px</option>
              <option value={3}>3 px</option>
              <option value={4}>4 px</option>
            </select>
          </div>
        )}
      </div>
      {hiddenOnTimeframe > 0 && (
        <div className="chart-drawing-timeframe-note" role="status">
          {hiddenOnTimeframe} drawing{hiddenOnTimeframe === 1 ? "" : "s"} hidden on this timeframe.
        </div>
      )}
      <div className="chart-drawing-touch-note">Drawing tools are desktop-only; chart touch gestures remain enabled.</div>
    </>
  );
}
