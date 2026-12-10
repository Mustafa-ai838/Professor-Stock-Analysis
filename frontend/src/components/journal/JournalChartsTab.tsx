import { useMemo, useState } from "react";
import { Edit3, Search, X } from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { journalDb } from "./journalDb.ts";
import { formatJournalDate, formatPctVal, formatRs } from "./journalEngine.ts";
import { ChartPictureDisplay, ChartPictureField } from "./JournalUI.tsx";
import type { JournalMistakeRecord, JournalSummaryData, JournalTradeView } from "./journalTypes.ts";

export function JournalChartsTab({
  trades,
  mistakes,
  summary,
  onChanged,
}: {
  trades: JournalTradeView[];
  mistakes: JournalMistakeRecord[];
  summary: JournalSummaryData;
  onChanged: () => Promise<void>;
}) {
  const [searchTerm, setSearchTerm] = useState("");
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [editingTrade, setEditingTrade] = useState<JournalTradeView | null>(null);
  const [entryChart, setEntryChart] = useState("");
  const [entryChartName, setEntryChartName] = useState<string | null>(null);
  const [exitChart, setExitChart] = useState("");
  const [exitChartName, setExitChartName] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [errMsg, setErrMsg] = useState("");

  const ascTrades = useMemo(() => [...trades].sort((a, b) => a.trade_no - b.trade_no), [trades]);

  const individualPnl = useMemo(
    () =>
      ascTrades
        .filter((t) => t.pnl_rs !== null)
        .map((t) => ({
          label: `#${t.trade_no} ${t.stock}`,
          pnl_rs: Number(t.pnl_rs),
        })),
    [ascTrades],
  );

  const winVsLoss = useMemo(() => {
    const closed = ascTrades.filter((t) => t.status === "CLOSED" && t.pnl_rs !== null);
    let wins = 0;
    let losses = 0;
    let winTotal = 0;
    let lossAbs = 0;
    for (const t of closed) {
      const p = Number(t.pnl_rs);
      if (p > 0) {
        wins += 1;
        winTotal += p;
      } else if (p < 0) {
        losses += 1;
        lossAbs += Math.abs(p);
      }
    }
    return {
      closedCount: closed.length,
      wins,
      losses,
      rows: [
        { name: "Winning Trades", amount_rs: Math.round(winTotal * 100) / 100, fill: "#22c55e" },
        { name: "Losing Trades", amount_rs: Math.round(lossAbs * 100) / 100, fill: "#ef4444" },
      ],
    };
  }, [ascTrades]);

  const mistakesMap = useMemo(() => {
    const map = new Map<number, JournalMistakeRecord[]>();
    for (const m of mistakes) {
      if (m.trade_no === null) continue;
      const list = map.get(m.trade_no) ?? [];
      list.push(m);
      map.set(m.trade_no, list);
    }
    return map;
  }, [mistakes]);

  const filteredGallery = useMemo(() => {
    const q = searchTerm.trim().toUpperCase();
    return [...trades]
      .filter((t) => {
        if (q && !t.stock.toUpperCase().includes(q) && !String(t.trade_no).includes(q)) return false;
        if (statusFilter !== "ALL" && t.status !== statusFilter) return false;
        return true;
      })
      .sort((a, b) => b.trade_no - a.trade_no);
  }, [trades, searchTerm, statusFilter]);

  function openChartModal(t: JournalTradeView) {
    setEditingTrade(t);
    setEntryChart(t.entry_chart ?? "");
    setEntryChartName(t.entry_chart_name ?? null);
    setExitChart(t.exit_chart ?? "");
    setExitChartName(t.exit_chart_name ?? null);
    setErrMsg("");
  }

  async function saveChartChanges() {
    if (!editingTrade) return;
    setSaving(true);
    setErrMsg("");
    try {
      await journalDb.updateTrade(editingTrade.id, {
        entry_chart: entryChart.trim() || null,
        entry_chart_name: entryChartName,
        exit_chart: exitChart.trim() || null,
        exit_chart_name: exitChartName,
      });
      await onChanged();
      setEditingTrade(null);
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not update charts.");
    } finally {
      setSaving(false);
    }
  }

  if (trades.length === 0) {
    return (
      <div className="pj-empty-card">
        <p>No trades logged yet. Add trades in Part 1 to see real P&amp;L analytics and attach Entry/Exit charts.</p>
      </div>
    );
  }

  return (
    <div className="pj-section">
      <div className="pj-grid-2">
        {/* 1. Cumulative Closed P&L */}
        <div className="pj-chart-card">
          <div className="pj-chart-card-head">
            <h4>Cumulative Closed P&amp;L</h4>
            <span className="pj-muted-xs">Ascending Trade No order</span>
          </div>
          {summary.equity_curve.length === 0 ? (
            <div className="pj-muted-xs" style={{ padding: "24px 0" }}>Close at least one trade to plot cumulative closed P&amp;L.</div>
          ) : (
            <div style={{ width: "100%", height: 220 }}>
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={summary.equity_curve} margin={{ top: 10, right: 14, left: 4, bottom: 4 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(148, 163, 184, 0.2)" />
                  <XAxis dataKey="trade_no" tickFormatter={(v) => `#${v}`} fontSize={11} stroke="var(--muted)" />
                  <YAxis fontSize={11} stroke="var(--muted)" width={64} />
                  <Tooltip formatter={(val: unknown) => [formatRs(Number(val), true), "Cumulative Closed P&L"]} labelFormatter={(l) => `Trade #${l}`} />
                  <ReferenceLine y={0} stroke="rgba(148, 163, 184, 0.45)" />
                  <Line type="monotone" dataKey="running_total_closed_pnl" stroke="#3b82f6" strokeWidth={2.2} dot={{ r: 3 }} isAnimationActive={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        {/* 2. Individual Trade P&L */}
        <div className="pj-chart-card">
          <div className="pj-chart-card-head">
            <h4>Individual Trade P&amp;L</h4>
            <span className="pj-muted-xs">Closed &amp; quoted open trades</span>
          </div>
          {individualPnl.length === 0 ? (
            <div className="pj-muted-xs" style={{ padding: "24px 0" }}>No P&amp;L values available yet (fill Exit Price or Current Price).</div>
          ) : (
            <div style={{ width: "100%", height: 220 }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={individualPnl} margin={{ top: 10, right: 14, left: 4, bottom: 4 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(148, 163, 184, 0.2)" />
                  <XAxis dataKey="label" fontSize={11} stroke="var(--muted)" />
                  <YAxis fontSize={11} stroke="var(--muted)" width={64} />
                  <Tooltip formatter={(val: unknown) => [formatRs(Number(val), true), "Trade P&L"]} />
                  <ReferenceLine y={0} stroke="rgba(148, 163, 184, 0.45)" />
                  <Bar dataKey="pnl_rs" isAnimationActive={false} radius={[4, 4, 0, 0]}>
                    {individualPnl.map((item, idx) => (
                      <Cell key={`ind-${idx}`} fill={item.pnl_rs >= 0 ? "#22c55e" : "#ef4444"} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        {/* 3. Winning Trades vs Losing Trades */}
        <div className="pj-chart-card">
          <div className="pj-chart-card-head">
            <h4>Winning Trades vs Losing Trades</h4>
            <span className="pj-muted-xs">Wins: <b className="pj-pos">{winVsLoss.wins}</b> · Losses: <b className="pj-neg">{winVsLoss.losses}</b></span>
          </div>
          {winVsLoss.closedCount === 0 ? (
            <div className="pj-muted-xs" style={{ padding: "24px 0" }}>No closed trades yet to compare wins vs losses.</div>
          ) : (
            <div style={{ width: "100%", height: 220 }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={winVsLoss.rows} margin={{ top: 10, right: 14, left: 4, bottom: 4 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(148, 163, 184, 0.2)" />
                  <XAxis dataKey="name" fontSize={11} stroke="var(--muted)" />
                  <YAxis fontSize={11} stroke="var(--muted)" width={64} />
                  <Tooltip formatter={(val: unknown) => [formatRs(Number(val)), "Gross Total"]} />
                  <Bar dataKey="amount_rs" isAnimationActive={false} radius={[4, 4, 0, 0]}>
                    {winVsLoss.rows.map((item, idx) => (
                      <Cell key={`wl-${idx}`} fill={item.fill} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        {/* 4. Monthly Performance */}
        <div className="pj-chart-card">
          <div className="pj-chart-card-head">
            <h4>Monthly Performance</h4>
            <span className="pj-muted-xs">By Sell / Buy month</span>
          </div>
          {summary.monthly_performance.length === 0 ? (
            <div className="pj-muted-xs" style={{ padding: "24px 0" }}>No monthly P&amp;L history yet.</div>
          ) : (
            <div style={{ width: "100%", height: 220 }}>
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={summary.monthly_performance} margin={{ top: 10, right: 14, left: 4, bottom: 4 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(148, 163, 184, 0.2)" />
                  <XAxis dataKey="month" fontSize={11} stroke="var(--muted)" />
                  <YAxis fontSize={11} stroke="var(--muted)" width={64} />
                  <Tooltip formatter={(val: unknown) => [formatRs(Number(val), true), "Monthly P&L"]} />
                  <ReferenceLine y={0} stroke="rgba(148, 163, 184, 0.45)" />
                  <Bar dataKey="total_pnl_rs" isAnimationActive={false} radius={[4, 4, 0, 0]}>
                    {summary.monthly_performance.map((item, idx) => (
                      <Cell key={`mo-${idx}`} fill={item.total_pnl_rs >= 0 ? "#22c55e" : "#ef4444"} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>
      </div>

      {/* Entry & Exit Chart Gallery */}
      <div className="pj-form-card">
        <div className="pj-toolbar">
          <div>
            <h4>Entry &amp; Exit Chart Screenshots</h4>
            <p className="pj-muted-xs">Upload (resized JPEG max 1280px in IndexedDB), Ctrl+V paste, or paste URLs inside fixed 16:9 frames.</p>
          </div>
        </div>

        <div className="pj-filter-bar" style={{ marginBottom: 12 }}>
          <div className="pj-filter-search">
            <Search size={14} />
            <input type="text" value={searchTerm} onChange={(e) => setSearchTerm(e.target.value)} placeholder="Filter charts by Stock or Trade #…" />
          </div>
          <select className="pj-input" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="ALL">All Status</option>
            <option value="OPEN">OPEN</option>
            <option value="CLOSED">CLOSED</option>
          </select>
        </div>

        {filteredGallery.length === 0 ? (
          <div className="pj-empty">No trades match your filter.</div>
        ) : (
          <div className="pj-cards-list">
            {filteredGallery.map((t) => {
              const linkedMistakes = mistakesMap.get(t.trade_no) ?? [];
              const pnlCls = t.pnl_rs === null ? "" : t.pnl_rs >= 0 ? "pj-pos" : "pj-neg";
              return (
                <div key={t.id} className="pj-trade-card">
                  <div className="pj-card-top">
                    <div>
                      <strong>#{t.trade_no} · {t.stock}</strong>{" "}
                      <span className={`pj-status-badge ${t.status === "OPEN" ? "is-open" : "is-closed"}`}>{t.status}</span>
                      <span className="pj-muted-xs" style={{ marginLeft: 8 }}>
                        Buy: {formatJournalDate(t.buy_date)} · Sell: {formatJournalDate(t.sell_date)} · Entry: {formatRs(t.entry_price)}
                        {t.exit_price !== null ? ` · Exit: ${formatRs(t.exit_price)}` : ""}
                      </span>
                    </div>
                    <div className="pj-toolbar-actions">
                      <span className={pnlCls}><b>{formatRs(t.pnl_rs, true)}</b> ({formatPctVal(t.return_percent)})</span>
                      <button type="button" className="button button-outline button-small" onClick={() => openChartModal(t)}>
                        <Edit3 size={12} /> Edit Charts
                      </button>
                    </div>
                  </div>
                  <div className="pj-grid-2">
                    <div>
                      <div className="pj-label" style={{ marginBottom: 4 }}>Entry Chart</div>
                      <ChartPictureDisplay label={`#${t.trade_no} ${t.stock} Entry Chart`} value={t.entry_chart} />
                    </div>
                    <div>
                      <div className="pj-label" style={{ marginBottom: 4 }}>Exit Chart</div>
                      <ChartPictureDisplay label={`#${t.trade_no} ${t.stock} Exit Chart`} value={t.exit_chart} />
                    </div>
                  </div>
                  <div className="pj-muted-xs">
                    <b>Enter:</b> {t.reason_enter || "—"} · <b>Exit:</b> {t.reason_exit || "—"} · <b>Last Remark:</b> {t.last_remark || "—"}
                    {linkedMistakes.length > 0 && <> · <b>Mistake:</b> {linkedMistakes.map((m) => m.mistake).join(" | ")}</>}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {editingTrade && (
        <div className="pj-modal-backdrop" onClick={() => setEditingTrade(null)}>
          <div className="pj-modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
            <div className="pj-modal-header">
              <h3>Edit Charts — Trade #{editingTrade.trade_no} {editingTrade.stock}</h3>
              <button type="button" className="icon-btn" onClick={() => setEditingTrade(null)} aria-label="Close"><X size={18} /></button>
            </div>
            <ChartPictureField label="Entry Chart" value={entryChart} fileName={entryChartName} onChange={(v, n) => { setEntryChart(v); setEntryChartName(n); }} />
            <ChartPictureField label="Exit Chart" value={exitChart} fileName={exitChartName} onChange={(v, n) => { setExitChart(v); setExitChartName(n); }} />
            {errMsg && <div className="pj-err-inline">{errMsg}</div>}
            <div className="pj-form-actions">
              <button type="button" className="button" disabled={saving} onClick={() => void saveChartChanges()}>{saving ? "Saving…" : "Save Charts"}</button>
              <button type="button" className="button button-outline" onClick={() => setEditingTrade(null)}>Cancel</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
