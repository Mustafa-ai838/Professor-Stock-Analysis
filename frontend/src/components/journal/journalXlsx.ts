import { calculatePositionSize, computeJournalSummary, enrichTradesWithRunningTotal } from "./journalEngine.ts";
import type { FullJournalSnapshot } from "./journalDb.ts";

function xmlEscape(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

function colLetter(colIdx: number): string {
  let n = colIdx;
  let res = "";
  while (n > 0) {
    const rem = (n - 1) % 26;
    res = String.fromCharCode(65 + rem) + res;
    n = Math.floor((n - 1) / 26);
  }
  return res;
}

type CellValue = string | number | boolean | null | undefined;

function cellXml(rowIdx: number, colIdx: number, val: CellValue, styleIdx = 0): string {
  const ref = `${colLetter(colIdx)}${rowIdx}`;
  const sAttr = styleIdx > 0 ? ` s="${styleIdx}"` : "";
  if (val === null || val === undefined || val === "") {
    return `<c r="${ref}"${sAttr}/>`;
  }
  if (typeof val === "number") {
    if (!Number.isFinite(val)) return `<c r="${ref}"${sAttr}/>`;
    return `<c r="${ref}"${sAttr}><v>${val}</v></c>`;
  }
  if (typeof val === "boolean") {
    return `<c r="${ref}" t="b"${sAttr}><v>${val ? 1 : 0}</v></c>`;
  }
  return `<c r="${ref}" t="inlineStr"${sAttr}><is><t xml:space="preserve">${xmlEscape(String(val))}</t></is></c>`;
}

// IEEE 802.3 CRC32 for pure ECMA-376 PKZIP STORE .xlsx generation (zero dependencies)
const CRC_TABLE = (() => {
  const tbl = new Uint32Array(256);
  for (let i = 0; i < 256; i++) {
    let c = i;
    for (let k = 0; k < 8; k++) {
      c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    tbl[i] = c >>> 0;
  }
  return tbl;
})();

function crc32(bytes: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < bytes.length; i++) {
    c = CRC_TABLE[(c ^ bytes[i]) & 0xff] ^ (c >>> 8);
  }
  return (c ^ 0xffffffff) >>> 0;
}

function buildZipStore(entries: Array<{ name: string; data: Uint8Array }>): Uint8Array {
  const enc = new TextEncoder();
  const localParts: Uint8Array[] = [];
  const centralParts: Uint8Array[] = [];
  let offset = 0;

  for (const entry of entries) {
    const nameBytes = enc.encode(entry.name);
    const crc = crc32(entry.data);
    const size = entry.data.length;

    const localHdr = new Uint8Array(30 + nameBytes.length);
    const lv = new DataView(localHdr.buffer);
    lv.setUint32(0, 0x04034b50, true); // Local file header signature
    lv.setUint16(4, 20, true); // Version needed
    lv.setUint16(6, 0x0800, true); // UTF-8 filename flag
    lv.setUint16(8, 0, true); // STORE (no compression)
    lv.setUint16(10, 0, true); // mod time
    lv.setUint16(12, 0x5421, true); // mod date
    lv.setUint32(14, crc, true);
    lv.setUint32(18, size, true);
    lv.setUint32(22, size, true);
    lv.setUint16(26, nameBytes.length, true);
    lv.setUint16(28, 0, true);
    localHdr.set(nameBytes, 30);

    localParts.push(localHdr, entry.data);

    const centralHdr = new Uint8Array(46 + nameBytes.length);
    const cv = new DataView(centralHdr.buffer);
    cv.setUint32(0, 0x02014b50, true);
    cv.setUint16(4, 20, true);
    cv.setUint16(6, 20, true);
    cv.setUint16(8, 0x0800, true);
    cv.setUint16(10, 0, true);
    cv.setUint16(12, 0, true);
    cv.setUint16(14, 0x5421, true);
    cv.setUint32(16, crc, true);
    cv.setUint32(20, size, true);
    cv.setUint32(24, size, true);
    cv.setUint16(28, nameBytes.length, true);
    cv.setUint16(30, 0, true);
    cv.setUint16(32, 0, true);
    cv.setUint16(34, 0, true);
    cv.setUint16(36, 0, true);
    cv.setUint32(38, 0, true);
    cv.setUint32(42, offset, true);
    centralHdr.set(nameBytes, 46);

    centralParts.push(centralHdr);
    offset += localHdr.length + size;
  }

  const centralSize = centralParts.reduce((s, p) => s + p.length, 0);
  const eocd = new Uint8Array(22);
  const ev = new DataView(eocd.buffer);
  ev.setUint32(0, 0x06054b50, true);
  ev.setUint16(4, 0, true);
  ev.setUint16(6, 0, true);
  ev.setUint16(8, entries.length, true);
  ev.setUint16(10, entries.length, true);
  ev.setUint32(12, centralSize, true);
  ev.setUint32(16, offset, true);
  ev.setUint16(20, 0, true);

  const totalLen = offset + centralSize + eocd.length;
  const out = new Uint8Array(totalLen);
  let pos = 0;
  for (const p of localParts) {
    out.set(p, pos);
    pos += p.length;
  }
  for (const p of centralParts) {
    out.set(p, pos);
    pos += p.length;
  }
  out.set(eocd, pos);
  return out;
}

export function buildWorkbookXlsxBytes(sheets: Array<{ name: string; rows: CellValue[][] }>): Uint8Array {
  const enc = new TextEncoder();
  const files: Array<{ name: string; data: Uint8Array }> = [];
  const ctOverrides: string[] = [
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
  ];
  const wbSheets: string[] = [];
  const wbRels: string[] = [
    '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>',
  ];

  sheets.forEach((sh, i) => {
    const idx = i + 1;
    const safeName = sh.name.replace(/[\\/*?:\[\]]/g, "_").slice(0, 31) || `Sheet${idx}`;
    ctOverrides.push(
      `<Override PartName="/xl/worksheets/sheet${idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`,
    );
    wbSheets.push(`<sheet name="${xmlEscape(safeName)}" sheetId="${idx}" r:id="rId${idx}"/>`);
    wbRels.push(
      `<Relationship Id="rId${idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet${idx}.xml"/>`,
    );

    const rowXmls = sh.rows.map((row, rIdx) => {
      const rNum = rIdx + 1;
      const cells = row.map((val, cIdx) => cellXml(rNum, cIdx + 1, val, rNum === 1 ? 1 : 0)).join("");
      return `<row r="${rNum}">${cells}</row>`;
    });
    const wsXml =
      '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
      '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' +
      `<sheetData>${rowXmls.join("")}</sheetData></worksheet>`;
    files.push({ name: `xl/worksheets/sheet${idx}.xml`, data: enc.encode(wsXml) });
  });

  files.push({
    name: "[Content_Types].xml",
    data: enc.encode(
      '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">' +
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.relationships+xml"/>' +
        '<Default Extension="xml" ContentType="application/xml"/>' +
        ctOverrides.join("") +
        "</Types>",
    ),
  });
  files.push({
    name: "_rels/.rels",
    data: enc.encode(
      '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>' +
        "</Relationships>",
    ),
  });
  files.push({
    name: "xl/workbook.xml",
    data: enc.encode(
      '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ' +
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">' +
        `<sheets>${wbSheets.join("")}</sheets></workbook>`,
    ),
  });
  files.push({
    name: "xl/_rels/workbook.xml.rels",
    data: enc.encode(
      '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
        wbRels.join("") +
        "</Relationships>",
    ),
  });
  files.push({
    name: "xl/styles.xml",
    data: enc.encode(
      '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' +
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' +
        '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>' +
        '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>' +
        '<fills count="2"><fill><patternFill patternType="none"/></fill>' +
        '<fill><patternFill patternType="gray125"/></fill></fills>' +
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>' +
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>' +
        '<cellXfs count="2">' +
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>' +
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>' +
        "</cellXfs></styleSheet>",
    ),
  });

  return buildZipStore(files);
}

function chartRefForExport(ref: string | null | undefined, fileName: string | null | undefined): string {
  if (!ref || !ref.trim()) return "";
  if (ref.startsWith("idb://")) {
    return `Local browser image (${fileName || ref}) - binary image stored in browser; use JSON Backup to archive image bytes`;
  }
  return ref;
}

export function exportFullWorkbookBytes(snapshot: FullJournalSnapshot): Uint8Array {
  const ascTrades = enrichTradesWithRunningTotal(snapshot.settings.capital, snapshot.trades, snapshot.mistakes);
  const summary = computeJournalSummary(snapshot.settings, ascTrades, snapshot.lists);
  const mistakesAsc = [...snapshot.mistakes].sort((a, b) => a.sr_no - b.sr_no);

  // 1. Part1
  const part1Rows: CellValue[][] = [
    [
      "Trade No", "Buy Date", "Sell Date", "Stock", "Sector",
      "Trading Style", "Reason to Enter", "Confidence", "Qty",
      "Entry Price", "Stop Loss", "Target", "Exit Price",
      "Reason to Exit", "Current Price", "Charges (Rs)",
    ],
  ];
  for (const t of ascTrades) {
    part1Rows.push([
      t.trade_no, t.buy_date, t.sell_date ?? "", t.stock, t.sector,
      t.trading_style, t.reason_enter, t.confidence, t.qty,
      t.entry_price, t.stop_loss, t.target ?? "", t.exit_price ?? "",
      t.reason_exit ?? "", t.current_price ?? "", t.charges_rs,
    ]);
  }

  // 2. Part2
  const part2Rows: CellValue[][] = [
    [
      "Trade No", "Stock", "Status", "Exposure (Rs)", "Risk if Stop Hit (Rs)",
      "Risk % of Capital", "P&L (Rs)", "Return %", "R:R Planned",
      "Last Remark", "Note", "Running Total Closed P&L (Rs)",
    ],
  ];
  for (const t of ascTrades) {
    part2Rows.push([
      t.trade_no, t.stock, t.status, t.exposure, t.risk_if_stop_hit,
      t.risk_percent_of_capital !== null ? Number(t.risk_percent_of_capital.toFixed(4)) : "",
      t.pnl_rs ?? "",
      t.return_percent !== null ? Number(t.return_percent.toFixed(4)) : "",
      t.rr_planned !== null ? Number(t.rr_planned.toFixed(4)) : "",
      t.last_remark ?? "",
      t.note ?? "",
      t.running_total_closed_pnl ?? "",
    ]);
  }

  // 3. Charts
  const chartsRows: CellValue[][] = [
    [
      "Trade No", "Stock", "ENTRY chart (on buy day)", "EXIT chart (on sell day)",
      "Status", "Buy Date", "Sell Date", "Entry Price", "Exit Price",
      "P&L (Rs)", "Return %", "Reason to Enter", "Reason to Exit", "Last Remark",
    ],
  ];
  for (const t of ascTrades) {
    chartsRows.push([
      t.trade_no,
      t.stock,
      chartRefForExport(t.entry_chart, t.entry_chart_name),
      chartRefForExport(t.exit_chart, t.exit_chart_name),
      t.status,
      t.buy_date,
      t.sell_date ?? "",
      t.entry_price,
      t.exit_price ?? "",
      t.pnl_rs ?? "",
      t.return_percent !== null ? Number(t.return_percent.toFixed(4)) : "",
      t.reason_enter,
      t.reason_exit ?? "",
      t.last_remark ?? "",
    ]);
  }

  // 4. Mistakes
  const mistakesRows: CellValue[][] = [["Sr No", "Trade No", "Mistake", "Learning", "Created At"]];
  for (const m of mistakesAsc) {
    mistakesRows.push([m.sr_no, m.trade_no ?? "", m.mistake, m.learning, m.created_at]);
  }

  // 5. Summary
  const acct = summary.account;
  const qual = summary.quality;
  const summaryRows: CellValue[][] = [
    ["Section", "Metric / Option", "Trades / Value", "Total P&L / Notes"],
    ["Account", "Startup Capital (Rs)", acct.startup_capital, ""],
    ["Account", "Closed P&L (Rs)", acct.closed_pnl, ""],
    ["Account", "Open P&L (Rs)", acct.open_pnl, ""],
    ["Account", "Total P&L (Rs)", acct.total_pnl, ""],
    ["Account", "Return on Capital %", acct.return_on_capital_percent !== null ? Number(acct.return_on_capital_percent.toFixed(4)) : "", ""],
    ["Quality", "Trades Closed", qual.trades_closed, ""],
    ["Quality", "Trades Open", qual.trades_open, ""],
    ["Quality", "Win Rate %", qual.win_rate_percent !== null ? Number(qual.win_rate_percent.toFixed(2)) : "", ""],
    ["Quality", "Average Win (Rs)", qual.avg_win_rs ?? "", ""],
    ["Quality", "Average Loss (Rs)", qual.avg_loss_rs ?? "", ""],
  ];
  const tableMap: Array<[string, keyof typeof summary.tables]> = [
    ["System vs Emotional", "system_vs_emotional"],
    ["Trading Style", "trading_style"],
    ["Last Remark (Closed Only)", "last_remark"],
    ["Confidence Meter (0-5)", "confidence_meter"],
    ["Reason to Exit", "reason_to_exit"],
    ["Reason to Enter", "reason_to_enter"],
  ];
  for (const [title, key] of tableMap) {
    for (const row of summary.tables[key]) {
      summaryRows.push([title, row.name, row.trades, row.total_pnl_rs]);
    }
  }

  // 6. Calculator
  const calcHeaderSample = calculatePositionSize(
    snapshot.settings.capital,
    snapshot.settings.risk_percent,
    snapshot.settings.fixed_risk_rs,
    null,
    null,
  );
  const calculatorRows: CellValue[][] = [
    ["Setting", "Value"],
    ["Startup Capital (B4)", snapshot.settings.capital],
    ["Risk Per Trade Decimal (B5)", snapshot.settings.risk_percent],
    ["Fixed Risk Rs Override (B7)", snapshot.settings.fixed_risk_rs ?? ""],
    ["Risk Rs Used (B6)", calcHeaderSample.risk_rs_used],
    [],
    ["Trade No", "Stock", "Entry Price", "Stop Loss", "Loss per Share", "Calculated Qty", "Saved Qty", "Exposure (Rs)", "Actual Risk (Rs)", "Exposure %", "Check"],
  ];
  for (const t of ascTrades) {
    const c = calculatePositionSize(
      snapshot.settings.capital,
      snapshot.settings.risk_percent,
      snapshot.settings.fixed_risk_rs,
      t.entry_price,
      t.stop_loss,
      t.target,
    );
    calculatorRows.push([
      t.trade_no,
      t.stock,
      t.entry_price,
      t.stop_loss,
      c.loss_per_share ?? "",
      c.quantity ?? "",
      t.qty,
      t.exposure,
      t.risk_if_stop_hit,
      t.risk_percent_of_capital !== null ? Number(t.risk_percent_of_capital.toFixed(4)) : "",
      c.check_text,
    ]);
  }

  // 7. Library
  const libraryRows: CellValue[][] = [
    ["Topics"],
    ["Topic", "Folder Link", "Note", "Archived"],
    ...snapshot.topics.map((tp) => [tp.topic, tp.folder_link ?? "", tp.note ?? "", tp.is_archived ? "Yes" : "No"]),
    [],
    ["Resources"],
    ["File Name", "Topic", "Key Point", "Priority", "Last Read", "File Link", "Notes", "Archived"],
    ...snapshot.resources.map((r) => [
      r.file_name,
      r.topic,
      r.key_point,
      r.priority,
      r.last_read ?? "",
      r.file_link ?? "",
      r.notes ?? "",
      r.is_archived ? "Yes" : "No",
    ]),
  ];

  // 8. Lists
  const maxList = Math.max(
    snapshot.lists.trading_style.length,
    snapshot.lists.reason_enter.length,
    snapshot.lists.reason_exit.length,
    snapshot.lists.last_remark.length,
    0,
  );
  const listsRows: CellValue[][] = [
    ["Trading Style", "Reason to Enter", "Confidence (0-5 Fixed)", "Reason to Exit", "Last Remark"],
  ];
  for (let i = 0; i < maxList; i++) {
    listsRows.push([
      snapshot.lists.trading_style[i]?.value ?? "",
      snapshot.lists.reason_enter[i]?.value ?? "",
      i <= 5 ? i : "",
      snapshot.lists.reason_exit[i]?.value ?? "",
      snapshot.lists.last_remark[i]?.value ?? "",
    ]);
  }

  // 9. Help
  const helpRows: CellValue[][] = [
    ["Section", "Instructions"],
    ["1. Privacy & Storage", "Records are stored privately inside your browser IndexedDB workspace with no separate login required."],
    ["2. Calculator", "Set Startup Capital, Risk %, or Fixed Risk override first. Check suggested Qty before buying."],
    ["3. Part 1", "Log Buy Date, Stock, Sector, Trading Style, Reason to Enter, Confidence (0-5), Qty, Entry, Stop, Target, Charges manually."],
    ["4. Part 2", "All Exposure, Risk, P&L, Return %, Planned R:R, and Running Closed P&L calculate automatically. Edit Last Remark & Note here."],
    ["5. Charts", "View P&L analytics and store 16:9 Entry/Exit screenshots (resized JPEG <= 1280px in IndexedDB or external image URLs)."],
    ["6. Mistakes", "Log every losing trade or negative Last Remark weekly for Sunday review."],
    ["7. Backup", "Export this 9-sheet Excel file regularly, or use JSON Backup & Restore in Lists/Part 1 to preserve uploaded images across browsers."],
  ];

  return buildWorkbookXlsxBytes([
    { name: "Part1", rows: part1Rows },
    { name: "Part2", rows: part2Rows },
    { name: "Charts", rows: chartsRows },
    { name: "Mistakes", rows: mistakesRows },
    { name: "Summary", rows: summaryRows },
    { name: "Calculator", rows: calculatorRows },
    { name: "Library", rows: libraryRows },
    { name: "Lists", rows: listsRows },
    { name: "Help", rows: helpRows },
  ]);
}
