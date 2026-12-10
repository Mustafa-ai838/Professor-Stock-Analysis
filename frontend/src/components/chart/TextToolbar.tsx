import type { ChangeEvent } from "react";
import { Bold, Italic, Lock, Settings, Unlock } from "lucide-react";

export type TextAlign = "left" | "center" | "right";
export type TextAnchor = "top" | "middle" | "bottom";
export type TextTemplate = "default" | "title" | "note";

export interface TextStyle {
  fontSize?: number;
  opacity?: number;
  bold?: boolean;
  italic?: boolean;
  align?: TextAlign;
  anchor?: TextAnchor;
  locked?: boolean;
  background?: string | null;
  backgroundOpacity?: number;
  border?: string | null;
  borderWidth?: number;
  wrap?: boolean;
  template?: TextTemplate;
}

export type ResolvedTextStyle = Required<TextStyle>;

interface TextToolbarProps {
  text: string;
  fontSize: number;
  color: string;
  opacity: number;
  bold: boolean;
  italic: boolean;
  align: TextAlign;
  anchor: TextAnchor;
  locked: boolean;
  background: string | null;
  backgroundOpacity: number;
  border: string | null;
  borderWidth: number;
  wrap: boolean;
  template: TextTemplate;
  advanced: boolean;
  onChange: (patch: Partial<TextStyle> & { text?: string; color?: string }) => void;
  onToggleAdvanced: () => void;
  onOk: () => void;
  onCancel: () => void;
}

const fontSizes = [10, 12, 14, 16, 18, 20, 24, 28, 32, 36, 48, 72];
const borderWidths = [1, 2, 3, 4];

export function TextToolbar({
  text,
  fontSize,
  color,
  opacity,
  bold,
  italic,
  align: _align,
  anchor: _anchor,
  locked,
  background,
  backgroundOpacity,
  border,
  borderWidth,
  wrap,
  template,
  advanced,
  onChange,
  onToggleAdvanced,
  onOk,
  onCancel,
}: TextToolbarProps) {
  const opacityPct = Math.max(0, Math.min(100, Math.round(opacity * 100)));
  const bgOpacityPct = Math.max(0, Math.min(100, Math.round((backgroundOpacity ?? 0.5) * 100)));
  const set = (patch: Partial<TextStyle> & { text?: string; color?: string }) => onChange(patch);

  return (
    <div className="chart-text-panel" role="dialog" aria-modal="true" aria-label="Text note settings">
      <div className="chart-text-panel-title">Text note</div>
      <input
        type="text"
        className="chart-text-input"
        value={text}
        onChange={(event: ChangeEvent<HTMLInputElement>) => set({ text: event.target.value })}
        placeholder="Type your note…"
        autoFocus
      />
      <div className="chart-text-row">
        <span className="chart-text-label">Size</span>
        <select
          className="chart-text-select"
          value={fontSize}
          onChange={(event: ChangeEvent<HTMLSelectElement>) => set({ fontSize: Number(event.target.value) })}
        >
          {fontSizes.map((size) => (
            <option key={size} value={size}>
              {size}
            </option>
          ))}
        </select>
        <span className="chart-text-label">Color</span>
        <input
          type="color"
          className="chart-text-color"
          value={color}
          onChange={(event: ChangeEvent<HTMLInputElement>) => set({ color: event.target.value })}
        />
        <span className="chart-text-label">Opacity {opacityPct}%</span>
        <input
          type="range"
          className="chart-text-slider"
          min="0"
          max="100"
          step="5"
          value={opacityPct}
          onChange={(event: ChangeEvent<HTMLInputElement>) => set({ opacity: Number(event.target.value) / 100 })}
        />
      </div>
      <div className="chart-text-row">
        <button type="button" className={`chart-text-btn ${bold ? "active" : ""}`} title="Bold" onClick={() => set({ bold: !bold })}>
          <Bold size={13} strokeWidth={1.6} />
        </button>
        <button type="button" className={`chart-text-btn ${italic ? "active" : ""}`} title="Italic" onClick={() => set({ italic: !italic })}>
          <Italic size={13} strokeWidth={1.6} />
        </button>
        <button type="button" className={`chart-text-btn ${locked ? "active" : ""}`} title={locked ? "Unlock" : "Lock"} onClick={() => set({ locked: !locked })}>
          {locked ? <Unlock size={12} strokeWidth={1.6} /> : <Lock size={12} strokeWidth={1.6} />}
        </button>
        <button type="button" className="chart-text-btn" title="Settings" onClick={onToggleAdvanced}>
          <Settings size={13} strokeWidth={1.6} />
        </button>
      </div>
      <div className="chart-text-row chart-text-actions">
        <button type="button" className="chart-text-btn-cancel" onClick={onCancel}>
          Cancel
        </button>
        <button type="button" className="chart-text-btn-ok" onClick={onOk}>
          OK
        </button>
      </div>
      {advanced && (
        <div className="chart-text-advanced">
          <div className="chart-text-row">
            <span className="chart-text-label">Background</span>
            <input
              type="color"
              className="chart-text-color"
              value={background ?? "#ffffff"}
              onChange={(event: ChangeEvent<HTMLInputElement>) => set({ background: event.target.value })}
            />
            <span className="chart-text-label">Bg {bgOpacityPct}%</span>
            <input
              type="range"
              className="chart-text-slider"
              min="0"
              max="100"
              step="5"
              value={bgOpacityPct}
              onChange={(event: ChangeEvent<HTMLInputElement>) => set({ backgroundOpacity: Number(event.target.value) / 100 })}
            />
          </div>
          <div className="chart-text-row">
            <span className="chart-text-label">Border</span>
            <input
              type="color"
              className="chart-text-color"
              value={border ?? "#2962ff"}
              onChange={(event: ChangeEvent<HTMLInputElement>) => set({ border: event.target.value })}
            />
            <span className="chart-text-label">Width</span>
            <select
              className="chart-text-select"
              value={borderWidth}
              onChange={(event: ChangeEvent<HTMLSelectElement>) => set({ borderWidth: Number(event.target.value) })}
            >
              {borderWidths.map((width) => (
                <option key={width} value={width}>
                  {width} px
                </option>
              ))}
            </select>
          </div>
          <div className="chart-text-row">
            <button type="button" className={`chart-text-btn ${wrap ? "active" : ""}`} title="Wrap text" onClick={() => set({ wrap: !wrap })}>
              Wrap
            </button>
            <span className="chart-text-label">Template</span>
            <select
              className="chart-text-select"
              value={template}
              onChange={(event: ChangeEvent<HTMLSelectElement>) => set({ template: event.target.value as TextTemplate })}
            >
              <option value="default">Default</option>
              <option value="title">Title</option>
              <option value="note">Note</option>
            </select>
          </div>
        </div>
      )}
    </div>
  );
}