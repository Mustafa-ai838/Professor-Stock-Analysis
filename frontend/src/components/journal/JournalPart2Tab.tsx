import { useMemo, useState } from "react";
import { ArrowUpDown, Check, Save, Search } from "lucide-react";
import { journalDb } from "./journalDb.ts";
import { formatPctVal, formatRs } from "./journalEngine.ts";
import { ListDropdownWithAdd } from "./JournalUI.tsx";
import type { JournalLists, JournalTradeView } from "./journalTypes.ts";

interface RowDraft {
  last_remark: string;
  note: string;
}

export function JournalPart2Tab({
  trades,
  lists,
  onChanged,
}: {
  trades: JournalTradeView[];
  lists: JournalLists;
  onChanged: () => Promise<void>;
}) {
  const [searchTerm, setSearchTerm] = useState("");
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [remarkFilter, setRemarkFilter] = useState("ALL");
  const [sortAsc, setSortAsc] = useState(true);

  const [drafts, setDrafts] = useState<Record<number, RowDraft>>({});
  const [savingId, setSavingId] = useState<number | null>(null);
  const [savedIds, setSavedIds] = useState<Record<number, boolean>>({});
  const [errMsg, setErrMsg] = useState("");

  function getDraft(t: JournalTradeView): RowDraft {
    return drafts[t.id] ?? {
      last_remark: t.last_remark ?? "",
      note: t.note ?? "",
    };
  }

  function updateDraft(t: JournalTradeView, patch: Partial<RowDraft>) {
    const cur = getDraft(t);
    setDrafts((prev) => ({ ...prev, [t.id]: { ...cur, ...patch } }));
    setSavedIds((prev) => ({ ...prev, [t.id]: false }));
  }

  function isDirty(t: JournalTradeView): boolean {
    const d = drafts[t.id];
    if (!d) return false;
    return d.last_remark !== (t.last_remark ?? "") || d.note !== (t.note ?? "");
  }

  async function saveRow(t: JournalTradeView) {
    const d = getDraft(t);
    setSavingId(t.id);
    setErrMsg("");
    try {
      await journalDb.updateTrade(t.id, {
        last_remark: d.last_remark.trim() || null,
        note: d.note.trim() || null,
      });
      await onChanged();
      setDrafts((prev) => {
        const next = { ...prev };
        delete next[t.id];
        return next;
      });
      setSavedIds((prev) => ({ ...prev, [t.id]: true }));
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : `Could not save Part 2 row #${t.trade_no}.`);
    } finally {
      setSavingId(null);
    }
  }

  const ordered = useMemo(() => {
    const q = searchTerm.trim().toUpperCase();
    const list = trades.filter((t) => {
      if (q && !t.stock.toUpperCase().includes(q) && !String(t.trade_no).includes(q)) return false;
      if (statusFilter !== "ALL" && t.status !== statusFilter) return false;
      if (remarkFilter !== "ALL") {
        if (remarkFilter === "__EMPTY__" && (t.last_remark ?? "").trim()) return false;
        if (remarkFilter !== "__EMPTY__" && (t.last_remark ?? "") !== remarkFilter) return false;
      }
      return true;
    });
    return list.sort((a, b) => (sortAsc ? a.trade_no - b.trade_no : b.trade_no - a.trade_no));
  }, [trades, searchTerm, statusFilter, remarkFilter, sortAsc]);

  const totals = useMemo(() => {
    let exposure = 0;
    let risk = 0;
    let pnl = 0;
    for (const t of ordered) {
      exposure += t.exposure;
      risk += t.risk_if_stop_hit;
      if (t.pnl_rs !== null) pnl += t.pnl_rs;
    }
    const closedAsc = [...ordered]
      .filter((t) => t.running_total_closed_pnl !== null)
      .sort((a, b) => a.trade_no - b.trade_no);
    const finalRunning = closedAsc.length ? closedAsc[closedAsc.length - 1].running_total_closed_pnl : null;
    return { exposure, risk, pnl, finalRunning };
  }, [ordered]);

  return (
    <div className="pj-section">
      <div className="pj-info-banner">
        <span>
          <b>Part 2 — Calculated Results:</b> Every Trade No matches Part 1 automatically. All formulas update live; only <b>Last Remark</b> and <b>Note</b> are editable here.
        </span>
      </div>

      <div className="pj-filter-bar">
        <div className="pj-filter-search">
          <Search size={14} />
          <input
            type="text"
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            placeholder="Filter by Trade # or Stock…"
          />
        </div>
        <select className="pj-input" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
          <option value="ALL">All Status</option>
          <option value="OPEN">OPEN</option>
          <option value="CLOSED">CLOSED</option>
        </select>
        <select className="pj-input" value={remarkFilter} onChange={(e) => setRemarkFilter(e.target.value)}>
          <option value="ALL">All Last Remarks</option>
          <option value="__EMPTY__">— Blank Remark —</option>
          {lists.last_remark.map((r) => (
            <option key={r.id} value={r.value}>{r.value}</option>
          ))}
        </select>
        <button type="button" className="button button-outline button-small" onClick={() => setSortAsc((s) => !s)}>
          <ArrowUpDown size={13} /> Trade # {sortAsc ? "1 → N" : "N → 1"}
        </button>
      </div>

      {errMsg && <div className="pj-alert pj-alert-error">{errMsg}</div>}

      {ordered.length === 0 ? (
        <div className="pj-empty-card">
          <p>{trades.length === 0 ? "No trades in Part 1 yet. Add a trade in Part 1 to view its calculated Part 2 results." : "No Part 2 rows match your filters."}</p>
        </div>
      ) : (
        <>
          <div className="pj-desktop-table-wrap">
            <table className="pj-table pj-table-compact">
              <thead>
                <tr>
                  <th>Trade No</th>
                  <th>Stock</th>
                  <th>Status</th>
                  <th className="text-right">Exposure (Rs)</th>
                  <th className="text-right">Risk if Stop Hit</th>
                  <th className="text-right">Risk %</th>
                  <th className="text-right">P&amp;L</th>
                  <th className="text-right">Return %</th>
                  <th className="text-right">Planned R:R</th>
                  <th className="text-right">Running Closed P&amp;L</th>
                  <th>Last Remark</th>
                  <th>Note</th>
                  <th>Save</th>
                </tr>
              </thead>
              <tbody>
                {ordered.map((t) => {
                  const d = getDraft(t);
                  const dirty = isDirty(t);
                  const saved = savedIds[t.id] && !dirty;
                  const pnlCls = t.pnl_rs === null ? "" : t.pnl_rs >= 0 ? "pj-pos" : "pj-neg";
                  return (
                    <tr key={t.id}>
                      <td><b>#{t.trade_no}</b></td>
                      <td><b>{t.stock}</b></td>
                      <td><span className={`pj-status-badge ${t.status === "OPEN" ? "is-open" : "is-closed"}`}>{t.status || "—"}</span></td>
                      <td className="text-right">{formatRs(t.exposure)}</td>
                      <td className="text-right">{formatRs(t.risk_if_stop_hit)}</td>
                      <td className="text-right">{formatPctVal(t.risk_percent_of_capital)}</td>
                      <td className={`text-right ${pnlCls}`}><b>{formatRs(t.pnl_rs, true)}</b></td>
                      <td className={`text-right ${pnlCls}`}>{formatPctVal(t.return_percent)}</td>
                      <td className="text-right">{t.rr_planned !== null ? `${t.rr_planned.toFixed(2)}R` : "—"}</td>
                      <td className={`text-right ${(t.running_total_closed_pnl ?? 0) >= 0 ? "pj-pos" : "pj-neg"}`}>
                        <b>{t.running_total_closed_pnl !== null ? formatRs(t.running_total_closed_pnl, true) : "—"}</b>
                      </td>
                      <td style={{ minWidth: 165 }}>
                        <select
                          className="pj-input pj-input-compact"
                          value={d.last_remark}
                          onChange={(e) => updateDraft(t, { last_remark: e.target.value })}
                          aria-label={`Last Remark for trade #${t.trade_no}`}
                        >
                          <option value="">— Select —</option>
                          {lists.last_remark.filter((o) => o.is_active).map((opt) => (
                            <option key={opt.id} value={opt.value}>{opt.value}</option>
                          ))}
                          {d.last_remark && !lists.last_remark.some((o) => o.is_active && o.value === d.last_remark) && (
                            <option value={d.last_remark}>{d.last_remark}</option>
                          )}
                        </select>
                      </td>
                      <td style={{ minWidth: 175 }}>
                        <input
                          type="text"
                          className="pj-input pj-input-compact"
                          value={d.note}
                          onChange={(e) => updateDraft(t, { note: e.target.value })}
                          placeholder="Add trade note…"
                          aria-label={`Note for trade #${t.trade_no}`}
                        />
                      </td>
                      <td>
                        <button
                          type="button"
                          className={`button button-small ${dirty ? "" : "button-outline"}`}
                          disabled={!dirty || savingId === t.id}
                          onClick={() => void saveRow(t)}
                        >
                          {savingId === t.id ? "Saving…" : saved ? <><Check size={12} /> Saved</> : <><Save size={12} /> Save</>}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
              <tfoot>
                <tr className="pj-totals-row">
                  <td colSpan={3}><b>Totals ({ordered.length})</b></td>
                  <td className="text-right"><b>{formatRs(totals.exposure)}</b></td>
                  <td className="text-right"><b>{formatRs(totals.risk)}</b></td>
                  <td />
                  <td className={`text-right ${totals.pnl >= 0 ? "pj-pos" : "pj-neg"}`}><b>{formatRs(totals.pnl, true)}</b></td>
                  <td colSpan={2} />
                  <td className={`text-right ${(totals.finalRunning ?? 0) >= 0 ? "pj-pos" : "pj-neg"}`}>
                    <b>{totals.finalRunning !== null ? formatRs(totals.finalRunning, true) : "—"}</b>
                  </td>
                  <td colSpan={3} />
                </tr>
              </tfoot>
            </table>
          </div>

          <div className="pj-mobile-cards">
            {ordered.map((t) => {
              const d = getDraft(t);
              const dirty = isDirty(t);
              const saved = savedIds[t.id] && !dirty;
              const pnlCls = t.pnl_rs === null ? "" : t.pnl_rs >= 0 ? "pj-pos" : "pj-neg";
              return (
                <div key={t.id} className="pj-trade-card">
                  <div className="pj-trade-card-top">
                    <div><span className="pj-card-no">#{t.trade_no}</span> <strong>{t.stock}</strong></div>
                    <span className={`pj-status-badge ${t.status === "OPEN" ? "is-open" : "is-closed"}`}>{t.status || "—"}</span>
                  </div>
                  <div className="pj-part2-card-grid">
                    <div><span className="pj-muted-xs">Exposure</span><div><b>{formatRs(t.exposure)}</b></div></div>
                    <div><span className="pj-muted-xs">Risk If Stop Hit</span><div>{formatRs(t.risk_if_stop_hit)} ({formatPctVal(t.risk_percent_of_capital)})</div></div>
                    <div><span className="pj-muted-xs">P&amp;L</span><div className={pnlCls}><b>{formatRs(t.pnl_rs, true)}</b></div></div>
                    <div><span className="pj-muted-xs">Return %</span><div className={pnlCls}><b>{formatPctVal(t.return_percent)}</b></div></div>
                    <div><span className="pj-muted-xs">Planned R:R</span><div>{t.rr_planned !== null ? `${t.rr_planned.toFixed(2)}R` : "—"}</div></div>
                    <div><span className="pj-muted-xs">Running Closed P&amp;L</span><div><b>{t.running_total_closed_pnl !== null ? formatRs(t.running_total_closed_pnl, true) : "—"}</b></div></div>
                  </div>
                  <ListDropdownWithAdd
                    label="Last Remark"
                    listName="last_remark"
                    options={lists.last_remark}
                    value={d.last_remark}
                    onChange={(v) => updateDraft(t, { last_remark: v })}
                    onListsUpdated={onChanged}
                    allowEmpty
                    emptyLabel="— Select Remark —"
                  />
                  <div className="pj-field-group">
                    <label className="pj-label">Note</label>
                    <input type="text" className="pj-input" value={d.note} onChange={(e) => updateDraft(t, { note: e.target.value })} placeholder="Add trade note…" />
                  </div>
                  <div className="pj-form-actions">
                    <button
                      type="button"
                      className={`button button-small ${dirty ? "" : "button-outline"}`}
                      disabled={!dirty || savingId === t.id}
                      onClick={() => void saveRow(t)}
                    >
                      {savingId === t.id ? "Saving…" : saved ? <><Check size={12} /> Saved</> : <><Save size={12} /> Save Remark &amp; Note</>}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}
