import { useEffect, useRef, useState, type ClipboardEvent } from "react";
import { Clipboard, ExternalLink, Maximize2, Plus, Trash2, Upload, X } from "lucide-react";
import { journalDb } from "./journalDb.ts";
import type { JournalListName, JournalListOption } from "./journalTypes.ts";

export function confidenceStyle(level: number | null | undefined): { bg: string; border: string; text: string } {
  switch (level) {
    case 0:
      return { bg: "rgba(239, 68, 68, 0.18)", border: "#ef4444", text: "#fca5a5" };
    case 1:
      return { bg: "rgba(249, 115, 22, 0.18)", border: "#f97316", text: "#fdba74" };
    case 2:
      return { bg: "rgba(245, 158, 11, 0.18)", border: "#f59e0b", text: "#fcd34d" };
    case 3:
      return { bg: "rgba(234, 179, 8, 0.18)", border: "#eab308", text: "#fde047" };
    case 4:
      return { bg: "rgba(132, 204, 22, 0.18)", border: "#84cc16", text: "#bef264" };
    case 5:
      return { bg: "rgba(34, 197, 94, 0.20)", border: "#22c55e", text: "#86efac" };
    default:
      return { bg: "rgba(148, 163, 184, 0.14)", border: "#64748b", text: "#cbd5e1" };
  }
}

export async function resizeImageToJpegBlob(file: Blob, maxWidth = 1280, quality = 0.8): Promise<Blob> {
  const bitmapUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image();
      el.onload = () => resolve(el);
      el.onerror = () => reject(new Error("Could not decode image."));
      el.src = bitmapUrl;
    });
    const ratio = img.width > maxWidth ? maxWidth / img.width : 1;
    const width = Math.max(1, Math.round(img.width * ratio));
    const height = Math.max(1, Math.round(img.height * ratio));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) return file;
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, width, height);
    ctx.drawImage(img, 0, 0, width, height);
    const jpegBlob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
    return jpegBlob ?? file;
  } finally {
    URL.revokeObjectURL(bitmapUrl);
  }
}

export function isExternalHttpLink(ref: string | null | undefined): boolean {
  return Boolean(ref && /^https?:\/\//i.test(ref.trim()));
}

export function PrivateChartImage({
  src,
  alt,
  onClick,
}: {
  src: string;
  alt: string;
  onClick?: () => void;
}) {
  const [resolvedUrl, setResolvedUrl] = useState<string | null>(null);
  const [err, setErr] = useState(false);

  useEffect(() => {
    let active = true;
    let objectUrl: string | null = null;
    setErr(false);
    setResolvedUrl(null);
    if (isExternalHttpLink(src)) {
      setResolvedUrl(src);
      return;
    }
    if (src.startsWith("idb://")) {
      journalDb
        .loadChartImageUrl(src)
        .then((url) => {
          if (!active) {
            if (url && url.startsWith("blob:")) URL.revokeObjectURL(url);
            return;
          }
          if (!url) {
            setErr(true);
            return;
          }
          if (url.startsWith("blob:")) objectUrl = url;
          setResolvedUrl(url);
        })
        .catch(() => {
          if (active) setErr(true);
        });
    } else {
      setErr(true);
    }
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [src]);

  if (err) return <div className="pj-chart-placeholder">Image unavailable on this browser</div>;
  if (!resolvedUrl) return <div className="pj-chart-placeholder">Loading chart…</div>;
  return <img src={resolvedUrl} alt={alt} className="pj-chart-img" onClick={onClick} />;
}

export function ChartViewerModal({ src, title, onClose }: { src: string; title: string; onClose: () => void }) {
  return (
    <div className="pj-lightbox" role="dialog" aria-modal="true" aria-label={title} onClick={onClose}>
      <div className="pj-lightbox-inner" onClick={(e) => e.stopPropagation()}>
        <div className="pj-lightbox-header">
          <span>{title}</span>
          <button type="button" className="icon-button" onClick={onClose} aria-label="Close image">
            <X size={18} />
          </button>
        </div>
        <div className="pj-lightbox-body">
          <PrivateChartImage src={src} alt={title} />
        </div>
      </div>
    </div>
  );
}

export function ChartPictureDisplay({
  value,
  label,
}: {
  value: string | null | undefined;
  label: string;
}) {
  const [zoomOpen, setZoomOpen] = useState(false);
  if (!value || !value.trim()) {
    return <div className="pj-chart-empty-inline">No {label.toLowerCase()}</div>;
  }
  const clean = value.trim();
  if (isExternalHttpLink(clean)) {
    return (
      <div className="pj-chart-link-box">
        <a href={clean} target="_blank" rel="noopener noreferrer" className="button button-outline button-small">
          <ExternalLink size={14} /> Open chart
        </a>
        <span className="pj-muted-xs">{clean}</span>
      </div>
    );
  }
  return (
    <>
      <div
        className="pj-chart-frame"
        onClick={() => setZoomOpen(true)}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => e.key === "Enter" && setZoomOpen(true)}
      >
        <PrivateChartImage src={clean} alt={label} />
        <span className="pj-chart-zoom-hint">
          <Maximize2 size={12} /> Tap to zoom
        </span>
      </div>
      {zoomOpen && <ChartViewerModal src={clean} title={label} onClose={() => setZoomOpen(false)} />}
    </>
  );
}

export function ChartPictureField({
  label,
  value,
  fileName,
  onChange,
}: {
  label: string;
  value: string;
  fileName?: string | null;
  onChange: (nextVal: string, nextName: string | null) => void;
}) {
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [linkDraft, setLinkDraft] = useState(isExternalHttpLink(value) ? value : "");
  const [zoomOpen, setZoomOpen] = useState(false);

  async function processBlobUpload(blob: Blob, name: string) {
    setErr("");
    setBusy(true);
    try {
      const shrunk = await resizeImageToJpegBlob(blob, 1280, 0.8);
      const idbRef = await journalDb.saveChartImage(shrunk, name);
      onChange(idbRef, name);
      setLinkDraft("");
    } catch (cause) {
      setErr(cause instanceof Error ? cause.message : "Could not save chart image.");
    } finally {
      setBusy(false);
    }
  }

  function handlePaste(e: ClipboardEvent<HTMLDivElement>) {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (const item of Array.from(items)) {
      if (item.type.startsWith("image/")) {
        e.preventDefault();
        const f = item.getAsFile();
        if (f) void processBlobUpload(f, f.name || "pasted-chart.jpg");
        return;
      }
    }
    const text = e.clipboardData?.getData("text")?.trim();
    if (text && /^https?:\/\//i.test(text)) {
      e.preventDefault();
      setLinkDraft(text);
      onChange(text, null);
    }
  }

  function applyLink() {
    const clean = linkDraft.trim();
    if (!clean) {
      onChange("", null);
      return;
    }
    if (!/^https?:\/\//i.test(clean)) {
      setErr("Chart URL must start with http:// or https://");
      return;
    }
    setErr("");
    onChange(clean, null);
  }

  return (
    <div className="pj-field-group">
      <label className="pj-label">{label}</label>
      <div className="pj-chart-picker">
        <div className="pj-chart-actions">
          <input
            ref={fileRef}
            type="file"
            accept="image/jpeg,image/png,image/webp"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void processBlobUpload(f, f.name);
              e.target.value = "";
            }}
          />
          <button type="button" className="button button-outline button-small" onClick={() => fileRef.current?.click()} disabled={busy}>
            <Upload size={13} /> {value ? "Replace image" : "Upload image"}
          </button>
          {value && (
            <button
              type="button"
              className="button button-outline button-small danger-action"
              onClick={() => {
                onChange("", null);
                setLinkDraft("");
              }}
            >
              <Trash2 size={13} /> Remove
            </button>
          )}
          {fileName && !isExternalHttpLink(value) && <span className="pj-muted-xs">{fileName}</span>}
        </div>

        <div className="pj-paste-zone" tabIndex={0} onPaste={handlePaste}>
          <Clipboard size={14} /> Click here and press <b>Ctrl+V</b> to paste a chart image from clipboard
        </div>

        <div className="pj-link-row">
          <input
            type="url"
            className="pj-input"
            value={linkDraft}
            onChange={(e) => setLinkDraft(e.target.value)}
            placeholder="Or paste chart image URL (https://...)"
          />
          <button type="button" className="button button-outline button-small" onClick={applyLink}>
            Use link
          </button>
        </div>

        {busy && <div className="pj-muted-xs">Resizing &amp; saving JPEG to browser storage…</div>}
        {err && <div className="pj-err-inline">{err}</div>}

        {value && !isExternalHttpLink(value) && (
          <div className="pj-chart-frame" onClick={() => setZoomOpen(true)}>
            <PrivateChartImage src={value} alt={label} />
            <span className="pj-chart-zoom-hint">
              <Maximize2 size={12} /> Tap to zoom
            </span>
          </div>
        )}
        {value && isExternalHttpLink(value) && (
          <div className="pj-chart-link-box">
            <a href={value} target="_blank" rel="noopener noreferrer" className="button button-outline button-small">
              <ExternalLink size={14} /> Open chart
            </a>
            <span className="pj-muted-xs">{value}</span>
          </div>
        )}
      </div>
      {zoomOpen && value && !isExternalHttpLink(value) && (
        <ChartViewerModal src={value} title={label} onClose={() => setZoomOpen(false)} />
      )}
    </div>
  );
}

export function ListDropdownWithAdd({
  label,
  listName,
  options,
  value,
  onChange,
  onListsUpdated,
  allowEmpty = false,
  emptyLabel = "— Choose —",
}: {
  label: string;
  listName: JournalListName;
  options: JournalListOption[];
  value: string;
  onChange: (val: string) => void;
  onListsUpdated: () => Promise<void>;
  allowEmpty?: boolean;
  emptyLabel?: string;
}) {
  const [adding, setAdding] = useState(false);
  const [newText, setNewText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const activeOpts = options.filter((o) => o.is_active);
  const hasCurrent = value && activeOpts.some((o) => o.value === value);

  async function saveNewOption() {
    const clean = newText.trim();
    if (!clean) return;
    setBusy(true);
    setErr("");
    try {
      const created = await journalDb.addListOption(listName, clean);
      await onListsUpdated();
      onChange(created.value);
      setNewText("");
      setAdding(false);
    } catch (cause) {
      setErr(cause instanceof Error ? cause.message : "Could not add option.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="pj-field-group">
      <div className="pj-label-row">
        <label className="pj-label">{label}</label>
        <button type="button" className="text-button" onClick={() => setAdding((v) => !v)}>
          <Plus size={12} /> Add new option
        </button>
      </div>
      <select className="pj-input" value={value} onChange={(e) => onChange(e.target.value)}>
        {allowEmpty && <option value="">{emptyLabel}</option>}
        {activeOpts.map((opt) => (
          <option key={opt.id} value={opt.value}>{opt.value}</option>
        ))}
        {value && !hasCurrent && <option value={value}>{value} (archived)</option>}
      </select>
      {adding && (
        <div className="pj-inline-add">
          <input
            type="text"
            className="pj-input pj-input-compact"
            value={newText}
            onChange={(e) => setNewText(e.target.value)}
            placeholder={`New ${label.toLowerCase()}…`}
            onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), void saveNewOption())}
          />
          <button type="button" className="button button-small" disabled={busy} onClick={() => void saveNewOption()}>
            Save
          </button>
        </div>
      )}
      {err && <div className="pj-err-inline">{err}</div>}
    </div>
  );
}
