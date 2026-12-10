export function JournalHelpTab({ storageMode }: { storageMode: "indexeddb" | "localstorage" }) {
  return (
    <div className="pj-section">
      <div className="pj-form-card">
        <h3>Trading Journal Help Guide</h3>
        <p className="pj-muted-xs" style={{ marginBottom: 14 }}>
          Read once, then follow this routine on every trade. All fields are maintained manually and saved privately in your browser ({storageMode === "indexeddb" ? "IndexedDB" : "LocalStorage"}) with no separate Journal login required.
        </p>

        <div className="pj-help-grid">
          <div className="pj-help-card">
            <h4>1. How to Add a Trade (Part 1)</h4>
            <p>Open <b>Part 1</b> and click <b>+ New Trade</b>. Enter Buy Date, Stock symbol, Sector, Trading Style, Reason to Enter, Confidence (0 to 5 before buying), Entry Price, Stop Loss, Target, Charges, and optional Entry Chart. Trade No increments automatically.</p>
          </div>

          <div className="pj-help-card">
            <h4>2. How Part 1 Works</h4>
            <p>Part 1 is your manual input sheet (columns A to P). Every purchase creates a distinct row and Trade No even if you trade the same stock multiple times (e.g. OGDC #1, OGDC #2). Search, sort, filter, edit, or close any trade directly.</p>
          </div>

          <div className="pj-help-card">
            <h4>3. How Part 2 Works</h4>
            <p>Part 2 matches Part 1 by Trade No and computes Exposure, Risk If Stop Hit, Risk %, P&amp;L, Return %, Planned R:R, and Running Total Closed P&amp;L automatically. Only <b>Last Remark</b> and <b>Note</b> are editable here.</p>
          </div>

          <div className="pj-help-card">
            <h4>4. How Calculator Works</h4>
            <p>Set Startup Capital (B4), Risk Percentage (B5), and optional Fixed Risk (B7). Enter Entry and Stop Loss to calculate <code>ROUNDDOWN(Risk Rs Used / Loss Per Share)</code>. Use <b>Send to Part 1 Trade Form</b> to copy values without auto-saving.</p>
          </div>

          <div className="pj-help-card">
            <h4>5. How to Close a Trade</h4>
            <p>Click an OPEN row in Part 1 and press <b>Close trade</b>. Enter Sell Date, Exit Price, Reason to Exit, Charges, and optional Exit Chart. After saving, choose your <b>Last Remark</b> (rate your execution process, not the financial outcome).</p>
          </div>

          <div className="pj-help-card">
            <h4>6. How to Record Mistakes</h4>
            <p>After every losing trade and every trade marked Half Hearted, Not Confident, or Out of System, add an entry in <b>Mistakes</b>. Trades missing a mistake show a yellow <b>Write a mistake</b> reminder dot. Review every Sunday for 10 minutes.</p>
          </div>

          <div className="pj-help-card">
            <h4>7. How Summary Is Calculated</h4>
            <p>Summary automatically aggregates Account totals (Startup Capital, Closed P&amp;L, Open P&amp;L, Return %), Trading Quality (Win Rate, Avg Win, Avg Loss), cumulative equity curve, and all 6 breakdown tables. Last Remark uses CLOSED trades only.</p>
          </div>

          <div className="pj-help-card">
            <h4>8. How Lists Are Managed</h4>
            <p>Use <b>Lists</b> (or inline <b>+ Add new option</b>) to customize Trading Style, Reason to Enter, Reason to Exit, and Last Remark. Options already used by saved trades cannot be deleted — hide them so historical trades keep their text. Confidence stays 0–5.</p>
          </div>

          <div className="pj-help-card">
            <h4>9. How to Back Up Journal Records</h4>
            <p>Your Journal is private to this browser and does not sync across devices automatically. In <b>Part 1</b>, use <b>Export to Excel</b> for a 9-sheet <code>.xlsx</code> workbook, or <b>Backup JSON</b> / <b>Restore JSON</b> to archive and move all records including resized chart images.</p>
          </div>
        </div>
      </div>
    </div>
  );
}
