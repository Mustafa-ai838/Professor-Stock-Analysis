import { useEffect, useState } from "react";
import { BookOpen, Edit3, Plus, Search, Trash2 } from "lucide-react";
import { journalDb } from "./journalDb.ts";
import type { JournalMistakeRecord, JournalTradeView } from "./journalTypes.ts";

export function JournalMistakesTab({
  mistakes,
  trades,
  preselectedTradeNo,
  onClearPreselect,
  onChanged,
}: {
  mistakes: JournalMistakeRecord[];
  trades: JournalTradeView[];
  preselectedTradeNo: number | null;
  onClearPreselect: () => void;
  onChanged: () => Promise<void>;
}) {
  const [tradeNo, setTradeNo] = useState(preselectedTradeNo ? String(preselectedTradeNo) : "");
  const [mistakeTxt, setMistakeTxt] = useState("");
  const [learningTxt, setLearningTxt] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [errMsg, setErrMsg] = useState("");
  const [searchFilter, setSearchFilter] = useState("");
  const [tradeFilter, setTradeFilter] = useState("ALL");

  useEffect(() => {
    if (preselectedTradeNo) {
      setTradeNo(String(preselectedTradeNo));
      onClearPreselect();
    }
  }, [preselectedTradeNo, onClearPreselect]);

  const stockByTradeNo = new Map(trades.map((t) => [t.trade_no, t.stock]));
  const ascTrades = [...trades].sort((a, b) => a.trade_no - b.trade_no);

  const visibleMistakes = mistakes.filter((m) => {
    if (tradeFilter === "GENERAL" && m.trade_no !== null) return false;
    if (tradeFilter !== "ALL" && tradeFilter !== "GENERAL" && String(m.trade_no ?? "") !== tradeFilter) return false;
    if (searchFilter.trim()) {
      const q = searchFilter.trim().toLowerCase();
      const stock = m.trade_no !== null ? (stockByTradeNo.get(m.trade_no) ?? "") : "";
      const hay = `${m.mistake} ${m.learning} ${stock} ${m.trade_no ?? ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  function startEdit(m: JournalMistakeRecord) {
    setEditingId(m.id);
    setTradeNo(m.trade_no !== null ? String(m.trade_no) : "");
    setMistakeTxt(m.mistake);
    setLearningTxt(m.learning);
    setErrMsg("");
  }

  function resetForm() {
    setEditingId(null);
    setTradeNo("");
    setMistakeTxt("");
    setLearningTxt("");
    setErrMsg("");
  }

  async function saveEntry() {
    if (!mistakeTxt.trim()) {
      setErrMsg("Please write what the mistake was.");
      return;
    }
    setSaving(true);
    setErrMsg("");
    const payload = {
      trade_no: tradeNo.trim() ? Number(tradeNo) : null,
      mistake: mistakeTxt.trim(),
      learning: learningTxt.trim(),
    };
    try {
      if (editingId !== null) {
        await journalDb.updateMistake(editingId, payload);
      } else {
        await journalDb.createMistake(payload);
      }
      resetForm();
      await onChanged();
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not save mistake.");
    } finally {
      setSaving(false);
    }
  }

  async function removeEntry(id: number) {
    try {
      await journalDb.deleteMistake(id);
      setConfirmDeleteId(null);
      if (editingId === id) resetForm();
      await onChanged();
    } catch (cause) {
      setErrMsg(cause instanceof Error ? cause.message : "Could not delete mistake.");
    }
  }

  return (
    <div className="pj-section">
      <div className="pj-reminder-banner">
        <BookOpen size={16} />
        <span>
          After every losing trade, and every trade marked Half Hearted / Not Confident / Out of System, add one line. Read this every Sunday for 10 minutes.
        </span>
      </div>

      <div className="pj-form-card">
        <h4>{editingId !== null ? "Edit Mistake" : "Add Mistake & Learning"}</h4>
        <div className="pj-grid-2">
          <div className="pj-field-group">
            <label className="pj-label">Trade No (optional)</label>
            <select className="pj-input" value={tradeNo} onChange={(e) => setTradeNo(e.target.value)}>
              <option value="">— General / Not linked to a trade —</option>
              {ascTrades.map((t) => (
                <option key={t.id} value={t.trade_no}>#{t.trade_no} · {t.stock} ({t.status})</option>
              ))}
            </select>
          </div>
        </div>
        <div className="pj-grid-2">
          <div className="pj-field-group">
            <label className="pj-label">Mistake *</label>
            <textarea className="pj-input" rows={2} value={mistakeTxt} onChange={(e) => setMistakeTxt(e.target.value)} placeholder="What mistake happened or rule was broken?" />
          </div>
          <div className="pj-field-group">
            <label className="pj-label">Learning</label>
            <textarea className="pj-input" rows={2} value={learningTxt} onChange={(e) => setLearningTxt(e.target.value)} placeholder="Rule or lesson to apply next time" />
          </div>
        </div>
        {errMsg && <div className="pj-err-inline">{errMsg}</div>}
        <div className="pj-form-actions">
          <button type="button" className="button button-small" disabled={saving} onClick={() => void saveEntry()}>
            <Plus size={14} /> {editingId !== null ? "Update Mistake" : "Add Mistake"}
          </button>
          {editingId !== null && (
            <button type="button" className="button button-outline button-small" onClick={resetForm}>Cancel</button>
          )}
        </div>
      </div>

      <div className="pj-filter-bar">
        <div className="pj-filter-search">
          <Search size={14} />
          <input type="text" value={searchFilter} onChange={(e) => setSearchFilter(e.target.value)} placeholder="Search mistakes or learning…" />
        </div>
        <select className="pj-input" value={tradeFilter} onChange={(e) => setTradeFilter(e.target.value)}>
          <option value="ALL">All Trades ({mistakes.length})</option>
          <option value="GENERAL">General Only</option>
          {ascTrades.map((t) => (
            <option key={t.id} value={String(t.trade_no)}>#{t.trade_no} · {t.stock}</option>
          ))}
        </select>
      </div>

      {visibleMistakes.length === 0 ? (
        <div className="pj-empty">{mistakes.length === 0 ? "No mistakes logged yet." : "No mistakes match your filter."}</div>
      ) : (
        <>
          <div className="pj-table-wrap pj-desktop-only">
            <table className="pj-table">
              <thead>
                <tr>
                  <th>Sr No</th>
                  <th>Trade No</th>
                  <th>Mistake</th>
                  <th>Learning</th>
                  <th className="text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {visibleMistakes.map((m) => {
                  const st = m.trade_no !== null ? stockByTradeNo.get(m.trade_no) : null;
                  return (
                    <tr key={m.id}>
                      <td>{m.sr_no}</td>
                      <td>{m.trade_no !== null ? `#${m.trade_no}${st ? ` · ${st}` : ""}` : "—"}</td>
                      <td>{m.mistake}</td>
                      <td>{m.learning || "—"}</td>
                      <td className="text-right">
                        <div className="pj-row-actions">
                          <button type="button" className="button button-outline button-small" onClick={() => startEdit(m)}>
                            <Edit3 size={12} /> Edit
                          </button>
                          {confirmDeleteId === m.id ? (
                            <button type="button" className="button button-danger button-small" onClick={() => void removeEntry(m.id)}>Are you sure?</button>
                          ) : (
                            <button type="button" className="button button-outline button-small" onClick={() => setConfirmDeleteId(m.id)}>
                              <Trash2 size={12} /> Delete
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="pj-cards-list pj-mobile-only">
            {visibleMistakes.map((m) => {
              const st = m.trade_no !== null ? stockByTradeNo.get(m.trade_no) : null;
              return (
                <div key={m.id} className="pj-trade-card">
                  <div className="pj-card-top">
                    <strong>Sr #{m.sr_no}</strong>
                    <span className="pj-muted-xs">{m.trade_no !== null ? `Trade #${m.trade_no}${st ? ` (${st})` : ""}` : "General"}</span>
                  </div>
                  <div className="pj-card-mistake-body">
                    <div><b>Mistake:</b> {m.mistake}</div>
                    {m.learning && <div><b>Learning:</b> {m.learning}</div>}
                  </div>
                  <div className="pj-row-actions">
                    <button type="button" className="button button-outline button-small" onClick={() => startEdit(m)}>Edit</button>
                    {confirmDeleteId === m.id ? (
                      <button type="button" className="button button-danger button-small" onClick={() => void removeEntry(m.id)}>Confirm Delete</button>
                    ) : (
                      <button type="button" className="button button-outline button-small" onClick={() => setConfirmDeleteId(m.id)}>Delete</button>
                    )}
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
