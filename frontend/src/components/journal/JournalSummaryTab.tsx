import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { formatPctVal, formatRs } from "./journalEngine.ts";
import type { JournalSummaryBucket, JournalSummaryData } from "./journalTypes.ts";

function SummaryBreakdownCard({
  title,
  rows,
  nameHeader = "Name",
}: {
  title: string;
  rows: JournalSummaryBucket[];
  nameHeader?: string;
}) {
  return (
    <div className="pj-summary-table-card">
      <h4>{title}</h4>
      <div className="pj-table-wrap">
        <table className="pj-table pj-table-compact">
          <thead>
            <tr>
              <th>{nameHeader}</th>
              <th className="text-right">Trades</th>
              <th className="text-right">Total P&amp;L</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.name}>
                <td>{r.name}</td>
                <td className="text-right">{r.trades}</td>
                <td className={`text-right ${r.total_pnl_rs > 0 ? "pj-pos" : r.total_pnl_rs < 0 ? "pj-neg" : ""}`}>
                  {r.total_pnl_rs === 0 ? "—" : formatRs(r.total_pnl_rs, true)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function JournalSummaryTab({ summary }: { summary: JournalSummaryData }) {
  const { account, quality, tables, equity_curve } = summary;

  return (
    <div className="pj-section">
      <div className="pj-grid-2">
        <div className="pj-kpi-card">
          <h4>Account Summary</h4>
          <div className="pj-kv-list">
            <div><span>Startup Capital</span><strong>{formatRs(account.startup_capital)}</strong></div>
            <div><span>Total Investment (Exposure)</span><strong>{formatRs(account.total_investment_rs)}</strong></div>
            <div><span>Total Proceeds (Closed)</span><strong>{formatRs(account.total_proceeds_rs)}</strong></div>
            <div><span>Closed P&amp;L</span><strong className={account.closed_pnl >= 0 ? "pj-pos" : "pj-neg"}>{formatRs(account.closed_pnl, true)}</strong></div>
            <div><span>Open P&amp;L</span><strong className={account.open_pnl >= 0 ? "pj-pos" : "pj-neg"}>{formatRs(account.open_pnl, true)}</strong></div>
            <div><span>Total P&amp;L</span><strong className={account.total_pnl >= 0 ? "pj-pos" : "pj-neg"}>{formatRs(account.total_pnl, true)}</strong></div>
            <div>
              <span>Return on Capital %</span>
              <strong className={(account.return_on_capital_percent ?? 0) >= 0 ? "pj-pos" : "pj-neg"}>
                {formatPctVal(account.return_on_capital_percent)}
              </strong>
            </div>
          </div>
        </div>

        <div className="pj-kpi-card">
          <h4>Trading Quality</h4>
          <div className="pj-kv-list">
            <div><span>Total Trades</span><strong>{quality.total_trades}</strong></div>
            <div><span>Trades Closed / Open</span><strong>{quality.trades_closed} / {quality.trades_open}</strong></div>
            <div>
              <span>Winning / Losing Trades</span>
              <strong><span className="pj-pos">{quality.winning_trades}</span> / <span className="pj-neg">{quality.losing_trades}</span></strong>
            </div>
            <div><span>Win Rate %</span><strong>{quality.win_rate_percent !== null ? formatPctVal(quality.win_rate_percent, 1) : "0.0%"}</strong></div>
            <div><span>Profit Factor</span><strong>{quality.profit_factor !== null ? quality.profit_factor.toFixed(2) : "—"}</strong></div>
            <div><span>Average P&amp;L</span><strong className={(quality.avg_pnl_rs ?? 0) >= 0 ? "pj-pos" : "pj-neg"}>{formatRs(quality.avg_pnl_rs, true)}</strong></div>
            <div><span className="pj-pos">Average Win</span><strong className="pj-pos">{formatRs(quality.avg_win_rs)}</strong></div>
            <div><span className="pj-neg">Average Loss</span><strong className="pj-neg">{formatRs(quality.avg_loss_rs)}</strong></div>
          </div>
        </div>
      </div>

      <div className="pj-chart-card">
        <div className="pj-chart-card-head">
          <h4>Cumulative CLOSED P&amp;L by Trade No</h4>
          <span className="pj-muted-xs">Calculated automatically</span>
        </div>
        {equity_curve.length === 0 ? (
          <div className="pj-muted-xs" style={{ padding: "18px 0" }}>Close your first trade to see your cumulative P&amp;L line chart.</div>
        ) : (
          <div style={{ width: "100%", height: 220 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={equity_curve} margin={{ top: 10, right: 16, left: 4, bottom: 4 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="rgba(148, 163, 184, 0.2)" />
                <XAxis dataKey="trade_no" tickFormatter={(v) => `#${v}`} fontSize={12} stroke="var(--muted)" />
                <YAxis fontSize={12} stroke="var(--muted)" width={64} />
                <Tooltip formatter={(v: unknown) => [formatRs(Number(v), true), "Cumulative Closed P&L"]} labelFormatter={(l) => `Trade #${l}`} />
                <Line type="monotone" dataKey="running_total_closed_pnl" stroke="#3b82f6" strokeWidth={2} dot={{ r: 3 }} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>

      <div className="pj-summary-tables-grid">
        <SummaryBreakdownCard title="1. System vs Emotional (Reason to Enter)" rows={tables.system_vs_emotional} />
        <SummaryBreakdownCard title="2. Trading Style" rows={tables.trading_style} />
        <SummaryBreakdownCard title="3. Last Remark (closed trades only)" rows={tables.last_remark} />
        <SummaryBreakdownCard title="4. Confidence Meter (0–5)" rows={tables.confidence_meter} nameHeader="Level" />
        <SummaryBreakdownCard title="5. Reason to Exit" rows={tables.reason_to_exit} />
        <SummaryBreakdownCard title="6. Reason to Enter (each)" rows={tables.reason_to_enter} />
      </div>
    </div>
  );
}
