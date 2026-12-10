import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  ArrowUpDown,
  CheckCircle2,
  Download,
  Edit3,
  PlusCircle,
  Search,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { journalDb, type FullJournalSnapshot } from "./journalDb.ts";
import {
  calculatePositionSize,
  formatJournalDate,
  formatPctVal,
  formatRs,
  todayPktDateInput,
  validateTradeInput,
} from "./journalEngine.ts";
import { exportFullWorkbookBytes } from "./journalXlsx.ts";
import {
  ChartPictureDisplay,
  ChartPictureField,
  confidenceStyle,
  ListDropdownWithAdd,
} from "./JournalUI.tsx";
import type {
  JournalCalculatorPrefill,
  JournalLists,
  JournalMistakeRecord,
  JournalSettings,
  JournalTradeInput,
  JournalTradeView,
} from "./journalTypes.ts";

type SortKey =
  | "trade_no"
  | "buy_date"
  | "sell_date"
  | "stock"
  | "entry_price"
  | "qty"
  | "exposure"
  | "exit_price"
  | "pnl_rs"
  | "return_percent"
  | "confidence";

export function JournalPart1Tab({
  snapshot,
  trades,
  mistakes,
  showNewForm,
  prefill,
  onClearPrefill,
  onToggleNewForm,
  onChanged,
  onAddMistakeForTrade,
}: {
  snapshot: FullJournalSnapshot;
  trades: JournalTradeView[];
  mistakes: JournalMistakeRecord[];
  showNewForm: boolean;
  prefill: JournalCalculatorPrefill | null;
  onClearPrefill: () => void;
  onToggleNewForm: (next: boolean) => void;
  onChanged: () => Promise<void>;
  onAddMistakeForTrade: (tradeNo: number) => void;
}) {
  const settings: JournalSettings = snapshot.settings;
  const lists: JournalLists = snapshot.lists;

  // Entry Form State (100% manual entry: Stock, Sector, Dates, Prices, Qty, Charges)
  const [stock, setStock] = useState("");
  const [sector, setSector] = useState("");
  const [buyDate, setBuyDate] = useState(todayPktDateInput());
  const [sellDate, setSellDate] = useState("");
  const [entryPrice, setEntryPrice] = useState("");
  const [stopLoss, setStopLoss] = useState("");
  const [target, setTarget] = useState("");
  const [exitPrice, setExitPrice] = useState("");
  const [currentPrice, setCurrentPrice] = useState("");
  const [chargesRs, setChargesRs] = useState("0");
  const [qty, setQty] = useState("");
  const [qtyManualEdited, setQtyManualEdited] = useState(false);

  const activeStyles = lists.trading_style.filter((x) => x.is_active);
  const activeEnters = lists.reason_enter.filter((x) => x.is_active);
  const activeExits = lists.reason_exit.filter((x) => x.is_active);
  const activeRemarks = lists.last_remark.filter((x) => x.is_active);

  const [tradingStyle, setTradingStyle] = useState(() => activeStyles[0]?.value ?? "");
  const [reasonEnter, setReasonEnter] = useState(() => activeEnters[0]?.value ?? "");
  const [reasonExit, setReasonExit] = useState("");
  const [confidence, setConfidence] = useState<number | null>(null);
  const [entryChart, setEntryChart] = useState("");
  const [entryChartName, setEntryChartName] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [formErrors, setFormErrors] = useState<Record<string, string>>({});
  const [savingNew, setSavingNew] = useState(false);
  const [confirmTooBig, setConfirmTooBig] = useState(false);

  useEffect(() => {
    if (!tradingStyle && activeStyles[0]?.value) setTradingStyle(activeStyles[0].value);
    if (!reasonEnter && activeEnters[0]?.value) setReasonEnter(activeEnters[0].value);
  }, [activeStyles, activeEnters, tradingStyle, reasonEnter]);

  useEffect(() => {
    if (!prefill) return;
    setStock(prefill.stock);
    setEntryPrice(prefill.entryPrice);
    setStopLoss(prefill.stopLoss);
    setTarget(prefill.target);
    if (prefill.qty) {
      setQty(prefill.qty);
      setQtyManualEdited(true);
    } else {
      setQty("");
      setQtyManualEdited(false);
    }
    onClearPrefill();
  }, [prefill, onClearPrefill]);

  const entryNum = entryPrice.trim() ? Number(entryPrice) : null;
  const stopNum = stopLoss.trim() ? Number(stopLoss) : null;
  const targetNum = target.trim() ? Number(target) : null;
  const liveCalc = calculatePositionSize(
    settings.capital,
    settings.risk_percent,
    settings.fixed_risk_rs,
    entryNum,
    stopNum,
    targetNum,
  );
  const effectiveQtyStr = qtyManualEdited ? qty : liveCalc.quantity !== null ? String(liveCalc.quantity) : "";
  const effectiveQtyNum = effectiveQtyStr.trim() ? Number(effectiveQtyStr) : NaN;
  const qtyChangedFromCalc =
    qtyManualEdited &&
    liveCalc.quantity !== null &&
    Number.isFinite(effectiveQtyNum) &&
    Math.round(effectiveQtyNum) !== liveCalc.quantity;
  const liveExposure =
    entryNum !== null && Number.isFinite(entryNum) && Number.isFinite(effectiveQtyNum) && effectiveQtyNum > 0
      ? entryNum * effectiveQtyNum
      : 0;
  const isTooBig = settings.capital > 0 && liveExposure > settings.capital;

  function resetNewForm() {
    setStock("");
    setSector("");
    setBuyDate(todayPktDateInput());
    setSellDate("");
    setEntryPrice("");
    setStopLoss("");
    setTarget("");
    setExitPrice("");
    setCurrentPrice("");
    setChargesRs("0");
    setQty("");
    setQtyManualEdited(false);
    setReasonExit("");
    setConfidence(null);
    setEntryChart("");
    setEntryChartName(null);
    setNote("");
    setFormErrors({});
  }

  async function submitNewTrade(bypassTooBig = false) {
    const payload: JournalTradeInput = {
      stock: stock.trim().toUpperCase(),
      sector: sector.trim(),
      buy_date: buyDate.trim(),
      sell_date: sellDate.trim() || null,
      trading_style: tradingStyle || (activeStyles[0]?.value ?? ""),
      reason_enter: reasonEnter || (activeEnters[0]?.value ?? ""),
      reason_exit: reasonExit.trim() || null,
      confidence: confidence ?? -1,
      qty: Number.isFinite(effectiveQtyNum) ? effectiveQtyNum : NaN,
      entry_price: entryPrice.trim() ? Number(entryPrice) : NaN,
      stop_loss: stopLoss.trim() ? Number(stopLoss) : NaN,
      target: target.trim() ? Number(target) : null,
      exit_price: exitPrice.trim() ? Number(exitPrice) : null,
      current_price: currentPrice.trim() ? Number(currentPrice) : null,
      charges_rs: chargesRs.trim() ? Number(chargesRs) : 0,
      last_remark: null,
      note: note.trim() || null,
      entry_chart: entryChart.trim() || null,
      exit_chart: null,
      entry_chart_name: entryChartName,
      exit_chart_name: null,
    };

    const errs = validateTradeInput(payload);
    if (payload.exit_price !== null && !payload.sell_date) {
      errs.sell_date = "Enter Sell Date when Exit Price is provided.";
    }
    setFormErrors(errs);
    if (Object.keys(errs).length > 0) return;

    if (isTooBig && !bypassTooBig) {
      setConfirmTooBig(true);
      return;
    }

    setSavingNew(true);
    setConfirmTooBig(false);
    try {
      await journalDb.createTrade(payload);
      await onChanged();
      resetNewForm();
      onToggleNewForm(false);
    } catch (cause) {
      setFormErrors({ submit: cause instanceof Error ? cause.message : "Could not save trade." });
    } finally {
      setSavingNew(false);
    }
  }

  function handleFormSubmit(e: FormEvent) {
    e.preventDefault();
    void submitNewTrade(false);
  }

  // Table Filters, Sorting, Pagination
  const [searchTerm, setSearchTerm] = useState("");
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [styleFilter, setStyleFilter] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [sortBy, setSortBy] = useState<SortKey>("trade_no");
  const [sortDir, setSortDir] = useState<"asc" | "desc">("desc");
  const [pageSize, setPageSize] = useState(25);
  const [pageIdx, setPageIdx] = useState(0);

  // Detail / Edit / Close / Delete Modal
  const [selectedTradeId, setSelectedTradeId] = useState<number | null>(null);
  const selectedTrade = useMemo(
    () => trades.find((t) => t.id === selectedTradeId) ?? null,
    [trades, selectedTradeId],
  );
  const selectedMistakes = useMemo(
    () => (selectedTrade ? mistakes.filter((m) => m.trade_no === selectedTrade.trade_no) : []),
    [mistakes, selectedTrade],
  );

  const [editMode, setEditMode] = useState(false);
  const [editDraft, setEditDraft] = useState<Record<string, string>>({});
  const [editEntryChartName, setEditEntryChartName] = useState<string | null>(null);
  const [editExitChartName, setEditExitChartName] = useState<string | null>(null);
  const [closingMode, setClosingMode] = useState(false);
  const [closeDraft, setCloseDraft] = useState({
    sell_date: todayPktDateInput(),
    exit_price: "",
    reason_exit: "",
    charges_rs: "0",
    exit_chart: "",
    exit_chart_name: null as string | null,
  });
  const [remarkPromptTradeId, setRemarkPromptTradeId] = useState<number | null>(null);
  const [remarkDraft, setRemarkDraft] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [modalErr, setModalErr] = useState("");
  const [statusNotice, setStatusNotice] = useState("");

  const jsonInputRef = useRef<HTMLInputElement | null>(null);

  const visibleTrades = useMemo(() => {
    const q = searchTerm.trim().toUpperCase();
    const filtered = trades.filter((t) => {
      if (q) {
        const hit =
          t.stock.toUpperCase().includes(q) ||
          t.sector.toUpperCase().includes(q) ||
          String(t.trade_no).includes(q) ||
          (t.note ?? "").toUpperCase().includes(q);
        if (!hit) return false;
      }
      if (statusFilter !== "ALL" && t.status !== statusFilter) return false;
      if (styleFilter && t.trading_style !== styleFilter) return false;
      if (dateFrom && t.buy_date < dateFrom) return false;
      if (dateTo && t.buy_date > dateTo) return false;
      return true;
    });

    const mult = sortDir === "asc" ? 1 : -1;
    const getVal = (t: JournalTradeView): number | string => {
      switch (sortBy) {
        case "trade_no":
          return t.trade_no;
        case "buy_date":
          return t.buy_date;
        case "sell_date":
          return t.sell_date ?? "";
        case "stock":
          return t.stock;
        case "entry_price":
          return t.entry_price;
        case "qty":
          return t.qty;
        case "exposure":
          return t.exposure;
        case "exit_price":
          return t.exit_price ?? -Infinity;
        case "pnl_rs":
          return t.pnl_rs ?? -Infinity;
        case "return_percent":
          return t.return_percent ?? -Infinity;
        case "confidence":
          return t.confidence;
      }
    };
    return [...filtered].sort((a, b) => {
      const va = getVal(a);
      const vb = getVal(b);
      if (typeof va === "number" && typeof vb === "number") {
        if (va === vb) return (b.trade_no - a.trade_no) * -mult;
        return (va - vb) * mult;
      }
      return String(va).localeCompare(String(vb)) * mult;
    });
  }, [trades, searchTerm, statusFilter, styleFilter, dateFrom, dateTo, sortBy, sortDir]);

  const totalPages = pageSize > 0 ? Math.max(1, Math.ceil(visibleTrades.length / pageSize)) : 1;
  const safePageIdx = Math.min(pageIdx, totalPages - 1);
  const pagedTrades = useMemo(() => {
    if (pageSize <= 0) return visibleTrades;
    return visibleTrades.slice(safePageIdx * pageSize, (safePageIdx + 1) * pageSize);
  }, [visibleTrades, pageSize, safePageIdx]);

  function toggleSort(col: SortKey) {
    if (sortBy === col) setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    else {
      setSortBy(col);
      setSortDir(col === "stock" || col === "buy_date" ? "asc" : "desc");
    }
    setPageIdx(0);
  }

  function renderSortTh(col: SortKey, label: string, right = false) {
    return (
      <th className={right ? "text-right" : ""}>
        <button type="button" className="pj-th-sort" onClick={() => toggleSort(col)}>
          <span>{label}</span>
          <ArrowUpDown size={11} className={sortBy === col ? "is-active" : ""} />
        </button>
      </th>
    );
  }

  function openDetail(t: JournalTradeView) {
    setSelectedTradeId(t.id);
    setEditMode(false);
    setClosingMode(false);
    setConfirmDelete(false);
    setModalErr("");
  }

  function startEdit(t: JournalTradeView) {
    setEditDraft({
      stock: t.stock,
      sector: t.sector,
      buy_date: t.buy_date,
      sell_date: t.sell_date ?? "",
      trading_style: t.trading_style,
      reason_enter: t.reason_enter,
      reason_exit: t.reason_exit ?? "",
      last_remark: t.last_remark ?? "",
      confidence: String(t.confidence),
      qty: String(t.qty),
      entry_price: String(t.entry_price),
      stop_loss: String(t.stop_loss),
      target: t.target !== null ? String(t.target) : "",
      exit_price: t.exit_price !== null ? String(t.exit_price) : "",
      current_price: t.current_price !== null ? String(t.current_price) : "",
      charges_rs: String(t.charges_rs ?? 0),
      note: t.note ?? "",
      entry_chart: t.entry_chart ?? "",
      exit_chart: t.exit_chart ?? "",
    });
    setEditEntryChartName(t.entry_chart_name ?? null);
    setEditExitChartName(t.exit_chart_name ?? null);
    setEditMode(true);
    setClosingMode(false);
    setModalErr("");
  }

  async function saveEdit() {
    if (!selectedTrade) return;
    const payload: JournalTradeInput = {
      stock: (editDraft.stock ?? "").trim().toUpperCase(),
      sector: (editDraft.sector ?? "").trim(),
      buy_date: (editDraft.buy_date ?? "").trim(),
      sell_date: (editDraft.sell_date ?? "").trim() || null,
      trading_style: editDraft.trading_style ?? "",
      reason_enter: editDraft.reason_enter ?? "",
      reason_exit: (editDraft.reason_exit ?? "").trim() || null,
      confidence: editDraft.confidence?.trim() ? Number(editDraft.confidence) : -1,
      qty: editDraft.qty?.trim() ? Number(editDraft.qty) : NaN,
      entry_price: editDraft.entry_price?.trim() ? Number(editDraft.entry_price) : NaN,
      stop_loss: editDraft.stop_loss?.trim() ? Number(editDraft.stop_loss) : NaN,
      target: editDraft.target?.trim() ? Number(editDraft.target) : null,
      exit_price: editDraft.exit_price?.trim() ? Number(editDraft.exit_price) : null,
      current_price: editDraft.current_price?.trim() ? Number(editDraft.current_price) : null,
      charges_rs: editDraft.charges_rs?.trim() ? Number(editDraft.charges_rs) : 0,
      last_remark: (editDraft.last_remark ?? "").trim() || null,
      note: (editDraft.note ?? "").trim() || null,
      entry_chart: (editDraft.entry_chart ?? "").trim() || null,
      exit_chart: (editDraft.exit_chart ?? "").trim() || null,
      entry_chart_name: editEntryChartName,
      exit_chart_name: editExitChartName,
    };
    const errs = validateTradeInput(payload);
    if (payload.exit_price !== null && !payload.sell_date) {
      errs.sell_date = "Sell Date is required when Exit Price is entered.";
    }
    if (Object.keys(errs).length > 0) {
      setModalErr(Object.values(errs).join(" "));
      return;
    }
    try {
      await journalDb.updateTrade(selectedTrade.id, payload);
      await onChanged();
      setEditMode(false);
      setModalErr("");
    } catch (cause) {
      setModalErr(cause instanceof Error ? cause.message : "Could not update trade.");
    }
  }

  function startClose(t: JournalTradeView) {
    setCloseDraft({
      sell_date: todayPktDateInput(),
      exit_price: t.current_price !== null ? String(t.current_price) : String(t.entry_price),
      reason_exit: activeExits[0]?.value ?? "",
      charges_rs: String(t.charges_rs ?? 0),
      exit_chart: t.exit_chart ?? "",
      exit_chart_name: t.exit_chart_name ?? null,
    });
    setClosingMode(true);
    setEditMode(false);
    setModalErr("");
  }

  async function saveClose() {
    if (!selectedTrade) return;
    const ep = closeDraft.exit_price.trim() ? Number(closeDraft.exit_price) : NaN;
    if (!Number.isFinite(ep) || ep <= 0) {
      setModalErr("Exit Price must be greater than 0.");
      return;
    }
    if (!closeDraft.sell_date || !/^\d{4}-\d{2}-\d{2}$/.test(closeDraft.sell_date)) {
      setModalErr("Valid Sell Date is required.");
      return;
    }
    if (closeDraft.sell_date < selectedTrade.buy_date) {
      setModalErr("Sell Date cannot be earlier than Buy Date.");
      return;
    }
    const chg = closeDraft.charges_rs.trim() ? Number(closeDraft.charges_rs) : 0;
    if (!Number.isFinite(chg) || chg < 0) {
      setModalErr("Charges cannot be negative.");
      return;
    }
    try {
      await journalDb.updateTrade(selectedTrade.id, {
        sell_date: closeDraft.sell_date,
        exit_price: ep,
        reason_exit: closeDraft.reason_exit.trim() || null,
        charges_rs: chg,
        exit_chart: closeDraft.exit_chart.trim() || null,
        exit_chart_name: closeDraft.exit_chart_name,
      });
      await onChanged();
      setClosingMode(false);
      setModalErr("");
      setRemarkDraft(selectedTrade.last_remark || activeRemarks[0]?.value || "Executed Well");
      setRemarkPromptTradeId(selectedTrade.id);
    } catch (cause) {
      setModalErr(cause instanceof Error ? cause.message : "Could not close trade.");
    }
  }

  async function saveRemarkPrompt() {
    if (remarkPromptTradeId === null) return;
    try {
      await journalDb.updateTrade(remarkPromptTradeId, {
        last_remark: remarkDraft.trim() || null,
      });
      await onChanged();
      setRemarkPromptTradeId(null);
    } catch (cause) {
      setModalErr(cause instanceof Error ? cause.message : "Could not save Last Remark.");
    }
  }

  async function deleteTrade() {
    if (!selectedTrade) return;
    try {
      await journalDb.deleteTrade(selectedTrade.id);
      setSelectedTradeId(null);
      await onChanged();
    } catch (cause) {
      setModalErr(cause instanceof Error ? cause.message : "Could not delete trade.");
    }
  }

  function handleExportExcel() {
    try {
      const bytes = exportFullWorkbookBytes(snapshot);
      const blob = new Blob([bytes.buffer as ArrayBuffer], {
        type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `Trading_Journal_${todayPktDateInput()}.xlsx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setStatusNotice("Exported 9-sheet Excel workbook (.xlsx).");
    } catch (cause) {
      setStatusNotice(cause instanceof Error ? cause.message : "Excel export failed.");
    }
  }

  async function handleExportJson() {
    try {
      const txt = await journalDb.exportJsonBackup();
      const blob = new Blob([txt], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `Trading_Journal_Backup_${todayPktDateInput()}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setStatusNotice("Full JSON backup (including local images) downloaded.");
    } catch (cause) {
      setStatusNotice(cause instanceof Error ? cause.message : "JSON backup failed.");
    }
  }

  async function handleRestoreJson(file: File) {
    try {
      const text = await file.text();
      const res = await journalDb.importJsonBackup(text);
      await onChanged();
      setStatusNotice(`Restored JSON backup (${res.trades} trades, ${res.mistakes} mistakes, ${res.resources} resources).`);
    } catch (cause) {
      setStatusNotice(cause instanceof Error ? cause.message : "Invalid JSON backup file.");
    }
  }

  return (
    <div className="pj-section">
      {/* Top Toolbar */}
      <div className="pj-toolbar">
        <div className="pj-toolbar-actions">
          <button
            type="button"
            className="button button-small"
            onClick={() => onToggleNewForm(!showNewForm)}
          >
            <PlusCircle size={14} /> {showNewForm ? "Hide Entry Form" : "+ New Trade"}
          </button>
          <span className="pj-muted-xs">
            Manual trade entry (auto Trade No). Enter Stock &amp; Sector manually.
          </span>
        </div>
        <div className="pj-toolbar-actions">
          <button type="button" className="button button-outline button-small" onClick={handleExportExcel}>
            <Download size={14} /> Export to Excel
          </button>
          <button type="button" className="button button-outline button-small" onClick={() => void handleExportJson()}>
            <Download size={14} /> Backup JSON
          </button>
          <input
            ref={jsonInputRef}
            type="file"
            accept=".json,application/json"
            hidden
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void handleRestoreJson(f);
              e.target.value = "";
            }}
          />
          <button type="button" className="button button-outline button-small" onClick={() => jsonInputRef.current?.click()}>
            <Upload size={14} /> Restore JSON
          </button>
        </div>
      </div>

      {statusNotice && (
        <div className="pj-alert pj-alert-ok pj-toolbar">
          <span>{statusNotice}</span>
          <button type="button" className="text-button" onClick={() => setStatusNotice("")}>Dismiss</button>
        </div>
      )}

      {/* Manual Part 1 Entry Form */}
      {showNewForm && (
        <form className="pj-form-card" onSubmit={handleFormSubmit} noValidate>
          <div className="pj-modal-header" style={{ marginBottom: 4 }}>
            <h3>Part 1 — Add Manual Trade</h3>
            <button type="button" className="icon-btn" onClick={() => onToggleNewForm(false)} aria-label="Close form">
              <X size={18} />
            </button>
          </div>

          <div className="pj-grid-2">
            <div className="pj-field-group">
              <label className="pj-label">D. Stock (manual symbol) *</label>
              <input
                type="text"
                className="pj-input"
                value={stock}
                onChange={(e) => setStock(e.target.value.toUpperCase())}
                placeholder="e.g. OGDC"
              />
              {formErrors.stock && <div className="pj-err-inline">{formErrors.stock}</div>}
            </div>
            <div className="pj-field-group">
              <label className="pj-label">E. Sector (manual text)</label>
              <input
                type="text"
                className="pj-input"
                value={sector}
                onChange={(e) => setSector(e.target.value)}
                placeholder="e.g. Oil & Gas Exploration"
              />
            </div>
          </div>

          <div className="pj-grid-2">
            <div className="pj-field-group">
              <label className="pj-label">B. Buy Date *</label>
              <input type="date" className="pj-input" value={buyDate} onChange={(e) => setBuyDate(e.target.value)} />
              {formErrors.buy_date && <div className="pj-err-inline">{formErrors.buy_date}</div>}
            </div>
            <div className="pj-field-group">
              <label className="pj-label">C. Sell Date (leave blank while OPEN)</label>
              <input type="date" className="pj-input" value={sellDate} onChange={(e) => setSellDate(e.target.value)} />
              {formErrors.sell_date && <div className="pj-err-inline">{formErrors.sell_date}</div>}
            </div>
          </div>

          <div className="pj-grid-3">
            <div className="pj-field-group">
              <label className="pj-label">J. Entry Price (Rs) *</label>
              <input
                type="number"
                step="0.01"
                min="0"
                className="pj-input"
                value={entryPrice}
                onChange={(e) => {
                  setEntryPrice(e.target.value);
                  if (!qtyManualEdited) setQty("");
                }}
                placeholder="e.g. 120"
              />
              {formErrors.entry_price && <div className="pj-err-inline">{formErrors.entry_price}</div>}
            </div>
            <div className="pj-field-group">
              <label className="pj-label">K. Stop Loss (Rs) *</label>
              <input
                type="number"
                step="0.01"
                min="0"
                className="pj-input"
                value={stopLoss}
                onChange={(e) => {
                  setStopLoss(e.target.value);
                  if (!qtyManualEdited) setQty("");
                }}
                placeholder="e.g. 112"
              />
              {formErrors.stop_loss && <div className="pj-err-inline">{formErrors.stop_loss}</div>}
            </div>
            <div className="pj-field-group">
              <label className="pj-label">L. Target (Rs)</label>
              <input
                type="number"
                step="0.01"
                min="0"
                className="pj-input"
                value={target}
                onChange={(e) => setTarget(e.target.value)}
                placeholder="e.g. 140"
              />
            </div>
          </div>

          <div className={`pj-calc-box ${liveCalc.check_status === "too_big" ? "is-warn" : liveCalc.check_status === "error" ? "is-error" : ""}`}>
            <div className="pj-calc-header">
              <span>Live Calculator Check</span>
              <span className={`pj-calc-check status-${liveCalc.check_status}`}>
                {liveCalc.check_status === "ok" && <CheckCircle2 size={14} />}
                {liveCalc.check_status === "too_big" && <AlertTriangle size={14} />}
                {liveCalc.check_text}
              </span>
            </div>
            <div className="pj-calc-metrics">
              <div><span>Risk Rs Used</span><strong>{formatRs(liveCalc.risk_rs_used)}</strong></div>
              <div><span>Loss / Share</span><strong>{liveCalc.loss_per_share !== null ? formatRs(liveCalc.loss_per_share) : "—"}</strong></div>
              <div><span>Suggested Qty</span><strong>{liveCalc.quantity !== null ? liveCalc.quantity : "—"}</strong></div>
              <div><span>Exposure</span><strong>{formatRs(liveCalc.exposure_rs)}</strong></div>
              <div><span>Actual Risk</span><strong>{formatRs(liveCalc.real_risk_rs)}</strong></div>
              <div><span>Exposure %</span><strong>{formatPctVal(liveCalc.exposure_percent)}</strong></div>
            </div>
          </div>

          <div className="pj-grid-3">
            <div className="pj-field-group">
              <div className="pj-label-row">
                <label className="pj-label">I. Qty *</label>
                {qtyManualEdited && liveCalc.quantity !== null && (
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => {
                      setQtyManualEdited(false);
                      setQty(String(liveCalc.quantity));
                    }}
                  >
                    Use calc ({liveCalc.quantity})
                  </button>
                )}
              </div>
              <input
                type="number"
                min="1"
                step="1"
                className="pj-input"
                value={effectiveQtyStr}
                onChange={(e) => {
                  setQtyManualEdited(true);
                  setQty(e.target.value);
                }}
                placeholder="625"
              />
              {qtyChangedFromCalc && (
                <div className="pj-warn-inline">Qty changed from calculator ({liveCalc.quantity})</div>
              )}
              {formErrors.qty && <div className="pj-err-inline">{formErrors.qty}</div>}
            </div>
            <div className="pj-field-group">
              <label className="pj-label">M. Exit Price (blank while OPEN)</label>
              <input
                type="number"
                step="0.01"
                min="0"
                className="pj-input"
                value={exitPrice}
                onChange={(e) => setExitPrice(e.target.value)}
                placeholder="Filled when closed"
              />
              {formErrors.exit_price && <div className="pj-err-inline">{formErrors.exit_price}</div>}
            </div>
            <div className="pj-field-group">
              <label className="pj-label">O. Current Price (manual, open only)</label>
              <input
                type="number"
                step="0.01"
                min="0"
                className="pj-input"
                value={currentPrice}
                onChange={(e) => setCurrentPrice(e.target.value)}
                placeholder="Optional manual quote"
              />
              {formErrors.current_price && <div className="pj-err-inline">{formErrors.current_price}</div>}
            </div>
          </div>

          <div className="pj-grid-3">
            <ListDropdownWithAdd
              label="F. Trading Style"
              listName="trading_style"
              options={lists.trading_style}
              value={tradingStyle}
              onChange={setTradingStyle}
              onListsUpdated={onChanged}
            />
            <ListDropdownWithAdd
              label="G. Reason to Enter"
              listName="reason_enter"
              options={lists.reason_enter}
              value={reasonEnter}
              onChange={setReasonEnter}
              onListsUpdated={onChanged}
            />
            <ListDropdownWithAdd
              label="N. Reason to Exit (optional)"
              listName="reason_exit"
              options={lists.reason_exit}
              value={reasonExit}
              onChange={setReasonExit}
              onListsUpdated={onChanged}
              allowEmpty
              emptyLabel="— None (OPEN) —"
            />
          </div>

          <div className="pj-grid-2">
            <div className="pj-field-group">
              <label className="pj-label">H. Confidence (0 = no confidence, 5 = very confident) *</label>
              <div className="pj-conf-buttons">
                {[0, 1, 2, 3, 4, 5].map((lvl) => {
                  const cs = confidenceStyle(lvl);
                  const active = confidence === lvl;
                  return (
                    <button
                      key={lvl}
                      type="button"
                      className={`pj-conf-btn ${active ? "is-active" : ""}`}
                      style={active ? { background: cs.bg, borderColor: cs.border, color: cs.text } : undefined}
                      onClick={() => {
                        setConfidence(lvl);
                        if (formErrors.confidence) setFormErrors({ ...formErrors, confidence: "" });
                      }}
                    >
                      {lvl}
                    </button>
                  );
                })}
              </div>
              {formErrors.confidence && <div className="pj-err-inline">{formErrors.confidence}</div>}
            </div>
            <div className="pj-field-group">
              <label className="pj-label">P. Charges (Rs)</label>
              <input
                type="number"
                min="0"
                step="0.01"
                className="pj-input"
                value={chargesRs}
                onChange={(e) => setChargesRs(e.target.value)}
              />
              {formErrors.charges_rs && <div className="pj-err-inline">{formErrors.charges_rs}</div>}
            </div>
          </div>

          <ChartPictureField
            label="Entry Chart (upload, Ctrl+V paste, or URL)"
            value={entryChart}
            fileName={entryChartName}
            onChange={(val, fname) => {
              setEntryChart(val);
              setEntryChartName(fname);
            }}
          />

          <div className="pj-field-group">
            <label className="pj-label">Note (optional)</label>
            <textarea
              className="pj-input"
              rows={2}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Setup notes, key price levels…"
            />
          </div>

          {formErrors.submit && <div className="pj-alert pj-alert-error">{formErrors.submit}</div>}

          <div className="pj-form-actions">
            <button type="submit" className="button" disabled={savingNew}>
              {savingNew ? "Saving trade…" : "Save Trade"}
            </button>
            <button type="button" className="button button-outline" onClick={resetNewForm}>
              Clear Form
            </button>
          </div>
        </form>
      )}

      {/* Search & Filter Bar */}
      <div className="pj-filter-bar">
        <div className="pj-filter-search">
          <Search size={14} />
          <input
            type="text"
            value={searchTerm}
            onChange={(e) => {
              setSearchTerm(e.target.value);
              setPageIdx(0);
            }}
            placeholder="Search by stock, sector, or Trade #…"
          />
        </div>
        <select className="pj-input" value={statusFilter} onChange={(e) => { setStatusFilter(e.target.value); setPageIdx(0); }}>
          <option value="ALL">All Status</option>
          <option value="OPEN">OPEN</option>
          <option value="CLOSED">CLOSED</option>
        </select>
        <select className="pj-input" value={styleFilter} onChange={(e) => { setStyleFilter(e.target.value); setPageIdx(0); }}>
          <option value="">All Styles</option>
          {activeStyles.map((s) => (
            <option key={s.id} value={s.value}>{s.value}</option>
          ))}
        </select>
        <input type="date" className="pj-input" value={dateFrom} onChange={(e) => { setDateFrom(e.target.value); setPageIdx(0); }} aria-label="Buy Date From" />
        <input type="date" className="pj-input" value={dateTo} onChange={(e) => { setDateTo(e.target.value); setPageIdx(0); }} aria-label="Buy Date To" />
      </div>

      {/* Empty State or Data Table / Cards */}
      {visibleTrades.length === 0 ? (
        <div className="pj-empty-card">
          <p>{trades.length === 0 ? "No trades yet. Tap + New Trade to enter your first trade manually." : "No trades match your filters."}</p>
          {trades.length === 0 && !showNewForm && (
            <button type="button" className="button" onClick={() => onToggleNewForm(true)}>+ New Trade</button>
          )}
        </div>
      ) : (
        <>
          <div className="pj-desktop-table-wrap">
            <table className="pj-table pj-table-compact">
              <thead>
                <tr>
                  {renderSortTh("trade_no", "Trade No")}
                  {renderSortTh("buy_date", "Buy Date")}
                  {renderSortTh("sell_date", "Sell Date")}
                  {renderSortTh("stock", "Stock")}
                  <th>Sector</th>
                  <th>Trading Style</th>
                  <th>Reason to Enter</th>
                  {renderSortTh("confidence", "Conf")}
                  {renderSortTh("qty", "Qty", true)}
                  {renderSortTh("entry_price", "Entry", true)}
                  <th className="text-right">Stop Loss</th>
                  <th className="text-right">Target</th>
                  {renderSortTh("exit_price", "Exit", true)}
                  <th>Reason to Exit</th>
                  <th className="text-right">Current Px</th>
                  <th className="text-right">Charges</th>
                  <th>Status</th>
                  {renderSortTh("pnl_rs", "P&L Rs", true)}
                  {renderSortTh("return_percent", "Return %", true)}
                </tr>
              </thead>
              <tbody>
                {pagedTrades.map((t) => {
                  const cs = confidenceStyle(t.confidence);
                  const pnlCls = t.pnl_rs === null ? "" : t.pnl_rs >= 0 ? "pj-pos" : "pj-neg";
                  return (
                    <tr key={t.id} onClick={() => openDetail(t)} className="pj-row-clickable">
                      <td><b>#{t.trade_no}</b></td>
                      <td>{formatJournalDate(t.buy_date)}</td>
                      <td>{formatJournalDate(t.sell_date)}</td>
                      <td>
                        <div className="pj-stock-cell">
                          <b>{t.stock}</b>
                          {t.needs_mistake_flag && <span className="pj-mistake-dot">● Write a mistake</span>}
                        </div>
                      </td>
                      <td>{t.sector || "—"}</td>
                      <td>{t.trading_style || "—"}</td>
                      <td style={{ maxWidth: 160 }}>{t.reason_enter || "—"}</td>
                      <td>
                        <span className="pj-conf-pill" style={{ background: cs.bg, borderColor: cs.border, color: cs.text }}>
                          {t.confidence}/5
                        </span>
                      </td>
                      <td className="text-right">{t.qty}</td>
                      <td className="text-right">{formatRs(t.entry_price)}</td>
                      <td className="text-right">{formatRs(t.stop_loss)}</td>
                      <td className="text-right">{t.target !== null ? formatRs(t.target) : "—"}</td>
                      <td className="text-right">{t.exit_price !== null ? formatRs(t.exit_price) : "—"}</td>
                      <td style={{ maxWidth: 155 }}>{t.reason_exit || "—"}</td>
                      <td className="text-right">{t.current_price !== null ? formatRs(t.current_price) : "—"}</td>
                      <td className="text-right">{formatRs(t.charges_rs)}</td>
                      <td>
                        <span className={`pj-status-badge ${t.status === "OPEN" ? "is-open" : "is-closed"}`}>{t.status || "—"}</span>
                      </td>
                      <td className={`text-right ${pnlCls}`}><b>{formatRs(t.pnl_rs, true)}</b></td>
                      <td className={`text-right ${pnlCls}`}>{formatPctVal(t.return_percent)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="pj-mobile-cards">
            {pagedTrades.map((t) => {
              const cs = confidenceStyle(t.confidence);
              const pnlCls = t.pnl_rs === null ? "" : t.pnl_rs >= 0 ? "pj-pos" : "pj-neg";
              return (
                <button key={t.id} type="button" className="pj-trade-card" onClick={() => openDetail(t)}>
                  <div className="pj-trade-card-top">
                    <div>
                      <span className="pj-card-no">#{t.trade_no}</span> <b>{t.stock}</b>
                      {t.sector && <div className="pj-muted-xs">{t.sector}</div>}
                    </div>
                    <span className={`pj-status-badge ${t.status === "OPEN" ? "is-open" : "is-closed"}`}>{t.status}</span>
                  </div>
                  <div className="pj-trade-card-mid">
                    <div>
                      <small>Buy: {formatJournalDate(t.buy_date)}{t.sell_date ? ` · Sell: ${formatJournalDate(t.sell_date)}` : ""}</small>
                      <div>Entry {formatRs(t.entry_price)} × {t.qty} ({formatRs(t.exposure)})</div>
                    </div>
                    <div className="pj-card-pnl">
                      <b className={pnlCls}>{formatRs(t.pnl_rs, true)}</b>
                      <small className={pnlCls}>{formatPctVal(t.return_percent)}</small>
                    </div>
                  </div>
                  <div className="pj-trade-card-bot">
                    <span>{t.trading_style || "—"}</span>
                    <span className="pj-conf-pill" style={{ background: cs.bg, borderColor: cs.border, color: cs.text }}>
                      Conf {t.confidence}
                    </span>
                  </div>
                  {t.needs_mistake_flag && <div className="pj-mistake-dot">● Write a mistake</div>}
                </button>
              );
            })}
          </div>

          {visibleTrades.length > 10 && (
            <div className="pj-pagination">
              <span className="pj-muted-xs">Showing {pagedTrades.length} of {visibleTrades.length} trades</span>
              <div className="pj-toolbar-actions">
                <select className="pj-input pj-input-compact" value={pageSize} onChange={(e) => { setPageSize(Number(e.target.value)); setPageIdx(0); }}>
                  <option value={25}>25 / page</option>
                  <option value={50}>50 / page</option>
                  <option value={0}>All</option>
                </select>
                {pageSize > 0 && totalPages > 1 && (
                  <>
                    <button type="button" className="button button-outline button-small" disabled={safePageIdx <= 0} onClick={() => setPageIdx((p) => p - 1)}>Prev</button>
                    <span className="pj-muted-xs">Page {safePageIdx + 1} / {totalPages}</span>
                    <button type="button" className="button button-outline button-small" disabled={safePageIdx >= totalPages - 1} onClick={() => setPageIdx((p) => p + 1)}>Next</button>
                  </>
                )}
              </div>
            </div>
          )}
        </>
      )}

      {/* Position TOO BIG Confirmation Modal */}
      {confirmTooBig && (
        <div className="pj-modal-backdrop" onClick={() => setConfirmTooBig(false)}>
          <div className="pj-modal pj-modal-sm" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
            <h3>Position TOO BIG</h3>
            <p className="pj-muted-xs">
              Exposure is {formatRs(liveExposure)}, exceeding your Startup Capital ({formatRs(settings.capital)}). Save anyway?
            </p>
            <div className="pj-form-actions">
              <button type="button" className="button button-danger" onClick={() => void submitNewTrade(true)}>Yes, Save Trade</button>
              <button type="button" className="button button-outline" onClick={() => setConfirmTooBig(false)}>Reduce Qty</button>
            </div>
          </div>
        </div>
      )}

      {/* Trade Detail / Edit / Close Modal */}
      {selectedTrade && (
        <div className="pj-modal-backdrop" onClick={() => setSelectedTradeId(null)}>
          <div className="pj-modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
            <div className="pj-modal-header">
              <div>
                <h3>Trade #{selectedTrade.trade_no} · {selectedTrade.stock}</h3>
                <span className="pj-muted-xs">{selectedTrade.sector || "Manual entry"}</span>
              </div>
              <button type="button" className="icon-button" onClick={() => setSelectedTradeId(null)} aria-label="Close detail">
                <X size={18} />
              </button>
            </div>

            {modalErr && <div className="pj-error-banner">{modalErr}</div>}

            {!editMode && !closingMode && (
              <div className="pj-detail-body">
                <div className="pj-detail-actions">
                  {selectedTrade.status === "OPEN" && (
                    <button type="button" className="button button-small" onClick={() => startClose(selectedTrade)}>
                      Close trade
                    </button>
                  )}
                  <button type="button" className="button button-outline button-small" onClick={() => startEdit(selectedTrade)}>
                    <Edit3 size={14} /> Edit
                  </button>
                  {!confirmDelete ? (
                    <button type="button" className="button button-outline button-small danger-action" onClick={() => setConfirmDelete(true)}>
                      <Trash2 size={14} /> Delete
                    </button>
                  ) : (
                    <div className="pj-confirm-del">
                      <span>Are you sure?</span>
                      <button type="button" className="button button-danger button-small" onClick={() => void deleteTrade()}>Yes, Delete</button>
                      <button type="button" className="button button-outline button-small" onClick={() => setConfirmDelete(false)}>Cancel</button>
                    </div>
                  )}
                </div>

                <div className="pj-detail-grid">
                  <div><label>Status</label><span>{selectedTrade.status}</span></div>
                  <div><label>Buy Date</label><span>{formatJournalDate(selectedTrade.buy_date)}</span></div>
                  <div><label>Sell Date</label><span>{formatJournalDate(selectedTrade.sell_date)}</span></div>
                  <div><label>Trading Style</label><span>{selectedTrade.trading_style || "—"}</span></div>
                  <div><label>Confidence</label><span>{selectedTrade.confidence} / 5</span></div>
                  <div><label>Qty</label><span>{selectedTrade.qty}</span></div>
                  <div><label>Entry Price</label><span>{formatRs(selectedTrade.entry_price)}</span></div>
                  <div><label>Stop Loss</label><span>{formatRs(selectedTrade.stop_loss)}</span></div>
                  <div><label>Target</label><span>{selectedTrade.target !== null ? formatRs(selectedTrade.target) : "—"}</span></div>
                  <div><label>Exit Price</label><span>{selectedTrade.exit_price !== null ? formatRs(selectedTrade.exit_price) : "—"}</span></div>
                  <div><label>Current Price</label><span>{selectedTrade.current_price !== null ? formatRs(selectedTrade.current_price) : "—"}</span></div>
                  <div><label>Charges</label><span>{formatRs(selectedTrade.charges_rs)}</span></div>
                  <div><label>Exposure</label><span>{formatRs(selectedTrade.exposure)}</span></div>
                  <div><label>Risk if Stop Hit</label><span>{formatRs(selectedTrade.risk_if_stop_hit)}</span></div>
                  <div><label>Risk % Capital</label><span>{formatPctVal(selectedTrade.risk_percent_of_capital)}</span></div>
                  <div><label>P&amp;L</label><b className={(selectedTrade.pnl_rs ?? 0) >= 0 ? "pj-pos" : "pj-neg"}>{formatRs(selectedTrade.pnl_rs, true)}</b></div>
                  <div><label>Return %</label><b className={(selectedTrade.return_percent ?? 0) >= 0 ? "pj-pos" : "pj-neg"}>{formatPctVal(selectedTrade.return_percent)}</b></div>
                  <div><label>Planned R:R</label><span>{selectedTrade.rr_planned !== null ? `${selectedTrade.rr_planned.toFixed(2)}R` : "—"}</span></div>
                  <div><label>Running Closed P&amp;L</label><span>{formatRs(selectedTrade.running_total_closed_pnl, true)}</span></div>
                  <div><label>Reason to Enter</label><span>{selectedTrade.reason_enter || "—"}</span></div>
                  <div><label>Reason to Exit</label><span>{selectedTrade.reason_exit || "—"}</span></div>
                  <div><label>Last Remark</label><span>{selectedTrade.last_remark || "—"}</span></div>
                </div>

                {selectedTrade.note && (
                  <div className="pj-detail-note">
                    <label>Note</label>
                    <p>{selectedTrade.note}</p>
                  </div>
                )}

                <div className="pj-detail-charts">
                  <div>
                    <label>Entry Chart</label>
                    <ChartPictureDisplay label="Entry Chart" value={selectedTrade.entry_chart} />
                  </div>
                  <div>
                    <label>Exit Chart</label>
                    <ChartPictureDisplay label="Exit Chart" value={selectedTrade.exit_chart} />
                  </div>
                </div>

                <div className="pj-detail-mistakes">
                  <div className="pj-mistakes-head">
                    <b>Mistakes logged for Trade #{selectedTrade.trade_no}</b>
                    <button
                      type="button"
                      className="text-button"
                      onClick={() => {
                        const no = selectedTrade.trade_no;
                        setSelectedTradeId(null);
                        onAddMistakeForTrade(no);
                      }}
                    >
                      + Add mistake
                    </button>
                  </div>
                  {selectedMistakes.length === 0 ? (
                    <div className="pj-muted-xs">No mistakes recorded for this trade.</div>
                  ) : (
                    <ul className="pj-mistake-mini-list">
                      {selectedMistakes.map((m) => (
                        <li key={m.id}><b>{m.mistake}</b>{m.learning ? ` — ${m.learning}` : ""}</li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            )}

            {closingMode && (
              <div className="pj-detail-form">
                <h4>Close Trade #{selectedTrade.trade_no}</h4>
                <div className="pj-grid-2">
                  <div className="pj-field-group">
                    <label className="pj-label">Sell Date *</label>
                    <input type="date" className="pj-input" value={closeDraft.sell_date} onChange={(e) => setCloseDraft({ ...closeDraft, sell_date: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Exit Price (Rs) *</label>
                    <input type="number" step="0.01" className="pj-input" value={closeDraft.exit_price} onChange={(e) => setCloseDraft({ ...closeDraft, exit_price: e.target.value })} />
                  </div>
                  <ListDropdownWithAdd
                    label="Reason to Exit"
                    listName="reason_exit"
                    options={lists.reason_exit}
                    value={closeDraft.reason_exit}
                    onChange={(val) => setCloseDraft({ ...closeDraft, reason_exit: val })}
                    onListsUpdated={onChanged}
                  />
                  <div className="pj-field-group">
                    <label className="pj-label">Charges (Rs)</label>
                    <input type="number" step="0.01" className="pj-input" value={closeDraft.charges_rs} onChange={(e) => setCloseDraft({ ...closeDraft, charges_rs: e.target.value })} />
                  </div>
                </div>
                <ChartPictureField
                  label="Exit Chart"
                  value={closeDraft.exit_chart}
                  fileName={closeDraft.exit_chart_name}
                  onChange={(val, fname) => setCloseDraft({ ...closeDraft, exit_chart: val, exit_chart_name: fname })}
                />
                <div className="pj-form-actions">
                  <button type="button" className="button" onClick={() => void saveClose()}>Save &amp; Close Trade</button>
                  <button type="button" className="button button-outline" onClick={() => setClosingMode(false)}>Cancel</button>
                </div>
              </div>
            )}

            {editMode && (
              <div className="pj-detail-form">
                <h4>Edit Trade #{selectedTrade.trade_no}</h4>
                <div className="pj-grid-2">
                  <div className="pj-field-group">
                    <label className="pj-label">Stock *</label>
                    <input type="text" className="pj-input" value={editDraft.stock} onChange={(e) => setEditDraft({ ...editDraft, stock: e.target.value.toUpperCase() })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Sector</label>
                    <input type="text" className="pj-input" value={editDraft.sector} onChange={(e) => setEditDraft({ ...editDraft, sector: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Buy Date *</label>
                    <input type="date" className="pj-input" value={editDraft.buy_date} onChange={(e) => setEditDraft({ ...editDraft, buy_date: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Sell Date</label>
                    <input type="date" className="pj-input" value={editDraft.sell_date} onChange={(e) => setEditDraft({ ...editDraft, sell_date: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Qty *</label>
                    <input type="number" min="1" step="1" className="pj-input" value={editDraft.qty} onChange={(e) => setEditDraft({ ...editDraft, qty: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Confidence (0-5)</label>
                    <select className="pj-input" value={editDraft.confidence} onChange={(e) => setEditDraft({ ...editDraft, confidence: e.target.value })}>
                      {[0, 1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
                    </select>
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Entry Price *</label>
                    <input type="number" step="0.01" className="pj-input" value={editDraft.entry_price} onChange={(e) => setEditDraft({ ...editDraft, entry_price: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Stop Loss *</label>
                    <input type="number" step="0.01" className="pj-input" value={editDraft.stop_loss} onChange={(e) => setEditDraft({ ...editDraft, stop_loss: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Target</label>
                    <input type="number" step="0.01" className="pj-input" value={editDraft.target} onChange={(e) => setEditDraft({ ...editDraft, target: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Exit Price</label>
                    <input type="number" step="0.01" className="pj-input" value={editDraft.exit_price} onChange={(e) => setEditDraft({ ...editDraft, exit_price: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Current Price (open)</label>
                    <input type="number" step="0.01" className="pj-input" value={editDraft.current_price} onChange={(e) => setEditDraft({ ...editDraft, current_price: e.target.value })} />
                  </div>
                  <div className="pj-field-group">
                    <label className="pj-label">Charges (Rs)</label>
                    <input type="number" step="0.01" min="0" className="pj-input" value={editDraft.charges_rs} onChange={(e) => setEditDraft({ ...editDraft, charges_rs: e.target.value })} />
                  </div>
                </div>
                <div className="pj-grid-2">
                  <ListDropdownWithAdd label="Trading Style" listName="trading_style" options={lists.trading_style} value={editDraft.trading_style} onChange={(v) => setEditDraft({ ...editDraft, trading_style: v })} onListsUpdated={onChanged} />
                  <ListDropdownWithAdd label="Reason to Enter" listName="reason_enter" options={lists.reason_enter} value={editDraft.reason_enter} onChange={(v) => setEditDraft({ ...editDraft, reason_enter: v })} onListsUpdated={onChanged} />
                  <ListDropdownWithAdd label="Reason to Exit" listName="reason_exit" options={lists.reason_exit} value={editDraft.reason_exit} onChange={(v) => setEditDraft({ ...editDraft, reason_exit: v })} onListsUpdated={onChanged} allowEmpty emptyLabel="— None —" />
                  <ListDropdownWithAdd label="Last Remark" listName="last_remark" options={lists.last_remark} value={editDraft.last_remark} onChange={(v) => setEditDraft({ ...editDraft, last_remark: v })} onListsUpdated={onChanged} allowEmpty emptyLabel="— None —" />
                </div>
                <div className="pj-field-group">
                  <label className="pj-label">Note</label>
                  <textarea className="pj-input" rows={2} value={editDraft.note} onChange={(e) => setEditDraft({ ...editDraft, note: e.target.value })} />
                </div>
                <ChartPictureField label="Entry Chart" value={editDraft.entry_chart} fileName={editEntryChartName} onChange={(v, fn) => { setEditDraft({ ...editDraft, entry_chart: v }); setEditEntryChartName(fn); }} />
                <ChartPictureField label="Exit Chart" value={editDraft.exit_chart} fileName={editExitChartName} onChange={(v, fn) => { setEditDraft({ ...editDraft, exit_chart: v }); setEditExitChartName(fn); }} />
                <div className="pj-form-actions">
                  <button type="button" className="button" onClick={() => void saveEdit()}>Save Changes</button>
                  <button type="button" className="button button-outline" onClick={() => setEditMode(false)}>Cancel</button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Last Remark Prompt after Closing */}
      {remarkPromptTradeId !== null && (
        <div className="pj-modal-backdrop" onClick={() => setRemarkPromptTradeId(null)}>
          <div className="pj-modal pj-modal-sm" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
            <h3>Rate your ACTION on Trade #{trades.find((x) => x.id === remarkPromptTradeId)?.trade_no}</h3>
            <p className="pj-muted-xs">Rate how you followed your system, not the P&amp;L outcome.</p>
            <ListDropdownWithAdd
              label="Last Remark"
              listName="last_remark"
              options={lists.last_remark}
              value={remarkDraft}
              onChange={setRemarkDraft}
              onListsUpdated={onChanged}
            />
            <div className="pj-form-actions">
              <button type="button" className="button" onClick={() => void saveRemarkPrompt()}>Save Remark</button>
              <button type="button" className="button button-outline" onClick={() => setRemarkPromptTradeId(null)}>Skip</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
