import { useEffect, useState } from "react";
import { AlertTriangle, ArrowRight, CheckCircle2, RotateCcw, Save } from "lucide-react";
import { journalDb } from "./journalDb.ts";
import { calculatePositionSize, formatPctVal, formatRs } from "./journalEngine.ts";
import type { JournalCalculatorPrefill, JournalSettings, JournalTradeView } from "./journalTypes.ts";

export function JournalCalculatorTab({
  settings,
  trades,
  onChanged,
  onSendToPart1,
}: {
  settings: JournalSettings;
  trades: JournalTradeView[];
  onChanged: () => Promise<void>;
  onSendToPart1: (prefill: JournalCalculatorPrefill) => void;
}) {
  const [capital, setCapital] = useState(String(settings.capital));
  const [riskPct, setRiskPct] = useState(String(Math.round(settings.risk_percent * 10000) / 100));
  const [fixedRisk, setFixedRisk] = useState(settings.fixed_risk_rs !== null ? String(settings.fixed_risk_rs) : "");

  const [stock, setStock] = useState("");
  const [entryPrice, setEntryPrice] = useState("");
  const [stopLoss, setStopLoss] = useState("");
  const [target, setTarget] = useState("");

  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  useEffect(() => {
    setCapital(String(settings.capital));
    setRiskPct(String(Math.round(settings.risk_percent * 10000) / 100));
    setFixedRisk(settings.fixed_risk_rs !== null ? String(settings.fixed_risk_rs) : "");
  }, [settings]);

  const capNum = capital.trim() ? Number(capital) : 0;
  const rpDecimal = riskPct.trim() ? Number(riskPct) / 100 : 0;
  const fixNum = fixedRisk.trim() ? Number(fixedRisk) : null;
  const entryNum = entryPrice.trim() ? Number(entryPrice) : null;
  const stopNum = stopLoss.trim() ? Number(stopLoss) : null;
  const targetNum = target.trim() ? Number(target) : null;

  const calc = calculatePositionSize(capNum, rpDecimal, fixNum, entryNum, stopNum, targetNum);

  async function saveDefaults() {
    if (!Number.isFinite(capNum) || capNum <= 0) {
      setErr("Startup Capital (B4) must be greater than 0.");
      return;
    }
    if (!Number.isFinite(rpDecimal) || rpDecimal <= 0 || rpDecimal > 1) {
      setErr("Risk Percentage (B5) must be between 0.01% and 100%.");
      return;
    }
    if (fixNum !== null && (!Number.isFinite(fixNum) || fixNum < 0)) {
      setErr("Fixed Risk (B7) cannot be negative.");
      return;
    }
    setSaving(true);
    setErr("");
    setMsg("");
    try {
      await journalDb.saveSettings({
        capital: capNum,
        risk_percent: rpDecimal,
        fixed_risk_rs: fixNum !== null && fixNum > 0 ? fixNum : null,
      });
      await onChanged();
      setMsg("Saved default Capital & Risk settings and recalculated all Part 2 / Summary metrics.");
    } catch (cause) {
      setErr(cause instanceof Error ? cause.message : "Could not save calculator defaults.");
    } finally {
      setSaving(false);
    }
  }

  function resetDefaults() {
    setCapital(String(settings.capital));
    setRiskPct(String(Math.round(settings.risk_percent * 10000) / 100));
    setFixedRisk(settings.fixed_risk_rs !== null ? String(settings.fixed_risk_rs) : "");
    setErr("");
    setMsg("");
  }

  const ascTrades = [...trades].sort((a, b) => a.trade_no - b.trade_no);

  return (
    <div className="pj-section">
      <div className="pj-form-card">
        <div className="pj-toolbar">
          <div>
            <h3>Position Size Calculator</h3>
            <p className="pj-muted-xs">
              B4 Capital · B5 Risk % · B7 Fixed Risk override · Quantity = ROUNDDOWN(Risk Rs Used / Loss Per Share).
            </p>
          </div>
          <div className="pj-toolbar-actions">
            <button type="button" className="button button-outline button-small" onClick={resetDefaults}>
              <RotateCcw size={13} /> Reset
            </button>
            <button type="button" className="button button-small" disabled={saving} onClick={() => void saveDefaults()}>
              <Save size={13} /> {saving ? "Saving…" : "Save Defaults"}
            </button>
          </div>
        </div>

        <div className="pj-grid-3">
          <div className="pj-field-group">
            <label className="pj-label">B4. Startup Capital (Rs)</label>
            <input type="number" min="1" step="1" className="pj-input" value={capital} onChange={(e) => setCapital(e.target.value)} />
          </div>
          <div className="pj-field-group">
            <label className="pj-label">B5. Risk Percentage (%)</label>
            <input type="number" min="0.01" max="100" step="0.1" className="pj-input" value={riskPct} onChange={(e) => setRiskPct(e.target.value)} />
          </div>
          <div className="pj-field-group">
            <label className="pj-label">B7. Fixed Risk in Rs (optional override)</label>
            <input type="number" min="0" step="1" className="pj-input" value={fixedRisk} onChange={(e) => setFixedRisk(e.target.value)} placeholder="Empty = use %" />
          </div>
        </div>

        {err && <div className="pj-err-inline">{err}</div>}
        {msg && <div className="pj-pos">{msg}</div>}

        <div className="pj-grid-2">
          <div className="pj-field-group">
            <label className="pj-label">Stock (manual text)</label>
            <input type="text" className="pj-input" value={stock} onChange={(e) => setStock(e.target.value.toUpperCase())} placeholder="e.g. OGDC" />
          </div>
          <div className="pj-field-group">
            <label className="pj-label">Entry Price (Rs)</label>
            <input type="number" step="0.01" min="0" className="pj-input" value={entryPrice} onChange={(e) => setEntryPrice(e.target.value)} placeholder="e.g. 120" />
          </div>
          <div className="pj-field-group">
            <label className="pj-label">Stop Loss (Rs)</label>
            <input type="number" step="0.01" min="0" className="pj-input" value={stopLoss} onChange={(e) => setStopLoss(e.target.value)} placeholder="e.g. 112" />
          </div>
          <div className="pj-field-group">
            <label className="pj-label">Target (Rs, optional)</label>
            <input type="number" step="0.01" min="0" className="pj-input" value={target} onChange={(e) => setTarget(e.target.value)} placeholder="e.g. 140" />
          </div>
        </div>

        <div className={`pj-calc-box ${calc.check_status === "too_big" ? "is-warn" : calc.check_status === "error" ? "is-error" : ""}`}>
          <div className="pj-calc-header">
            <span>Calculated Results</span>
            <span className={`pj-calc-check status-${calc.check_status}`}>
              {calc.check_status === "ok" && <CheckCircle2 size={14} />}
              {calc.check_status === "too_big" && <AlertTriangle size={14} />}
              {calc.check_text}
            </span>
          </div>
          <div className="pj-calc-metrics">
            <div><span>Risk Rs Used</span><strong>{formatRs(calc.risk_rs_used)}</strong></div>
            <div><span>Loss Per Share</span><strong>{calc.loss_per_share !== null ? formatRs(calc.loss_per_share) : "—"}</strong></div>
            <div><span>Quantity</span><strong>{calc.quantity !== null ? calc.quantity : "—"}</strong></div>
            <div><span>Exposure</span><strong>{formatRs(calc.exposure_rs)}</strong></div>
            <div><span>Actual Risk</span><strong>{formatRs(calc.real_risk_rs)}</strong></div>
            <div><span>Exposure %</span><strong>{formatPctVal(calc.exposure_percent)}</strong></div>
            <div><span>Planned R:R</span><strong>{calc.rr_planned !== null ? `${calc.rr_planned.toFixed(2)}R` : "—"}</strong></div>
          </div>
        </div>

        <div className="pj-form-actions">
          <button
            type="button"
            className="button"
            disabled={!entryPrice.trim() || !stopLoss.trim() || calc.quantity === null || calc.quantity <= 0}
            onClick={() =>
              onSendToPart1({
                stock,
                entryPrice,
                stopLoss,
                target,
                qty: calc.quantity !== null ? String(calc.quantity) : "",
              })
            }
          >
            Send to Part 1 Trade Form <ArrowRight size={14} />
          </button>
          <span className="pj-muted-xs">Only copies numbers to the form — nothing is saved until you press Save Trade in Part 1.</span>
        </div>
      </div>

      <div className="pj-form-card">
        <h4>Saved Trades Sizing Check ({ascTrades.length})</h4>
        {ascTrades.length === 0 ? (
          <p className="pj-muted-xs">No saved trades yet.</p>
        ) : (
          <div className="pj-table-wrap">
            <table className="pj-table pj-table-compact">
              <thead>
                <tr>
                  <th>Trade No</th>
                  <th>Stock</th>
                  <th className="text-right">Entry</th>
                  <th className="text-right">Stop Loss</th>
                  <th className="text-right">Loss/Share</th>
                  <th className="text-right">Calc Qty</th>
                  <th className="text-right">Saved Qty</th>
                  <th className="text-right">Exposure</th>
                  <th className="text-right">Actual Risk</th>
                  <th className="text-right">Exposure %</th>
                  <th>Check</th>
                </tr>
              </thead>
              <tbody>
                {ascTrades.map((t) => {
                  const rowCalc = calculatePositionSize(capNum, rpDecimal, fixNum, t.entry_price, t.stop_loss, t.target);
                  const rowTooBig = capNum > 0 && t.exposure > capNum;
                  return (
                    <tr key={t.id}>
                      <td><b>#{t.trade_no}</b></td>
                      <td><b>{t.stock}</b></td>
                      <td className="text-right">{formatRs(t.entry_price)}</td>
                      <td className="text-right">{formatRs(t.stop_loss)}</td>
                      <td className="text-right">{rowCalc.loss_per_share !== null ? formatRs(rowCalc.loss_per_share) : "—"}</td>
                      <td className="text-right">{rowCalc.quantity ?? "—"}</td>
                      <td className="text-right"><b>{t.qty}</b></td>
                      <td className="text-right">{formatRs(t.exposure)}</td>
                      <td className="text-right">{formatRs(t.risk_if_stop_hit)}</td>
                      <td className="text-right">{formatPctVal(capNum > 0 ? (t.exposure / capNum) * 100 : null)}</td>
                      <td>
                        <span className={`pj-calc-check status-${rowTooBig ? "too_big" : rowCalc.check_status}`}>
                          {rowTooBig ? "TOO BIG: reduce Qty" : rowCalc.check_text}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
