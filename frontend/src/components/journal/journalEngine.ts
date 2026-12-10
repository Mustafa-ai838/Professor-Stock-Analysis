import type {
  JournalCalcResult,
  JournalListName,
  JournalLists,
  JournalMistakeRecord,
  JournalSettings,
  JournalSummaryBucket,
  JournalSummaryData,
  JournalTradeInput,
  JournalTradeRecord,
  JournalTradeView,
} from "./journalTypes.ts";

export const DEFAULT_CAPITAL = 500000;
export const DEFAULT_RISK_PERCENT = 0.01;

export const NEGATIVE_REMARKS = new Set([
  "Half Hearted",
  "Not Confident",
  "Out of System",
]);

export const INITIAL_LIST_SEEDS: Record<JournalListName, string[]> = {
  trading_style: ["Swing", "Positional", "Long Term", "Intraday"],
  reason_enter: [
    "System: Support/Resistance",
    "System: PRD",
    "System: Range Shift",
    "System: Volatility",
    "System: Candle Pattern",
    "System: Divergence",
    "System: Cup Pattern",
    "Emotional: Bought on Impulse",
    "Emotional: Bought on Friend Tip",
    "Emotional: Bought on Gut Feeling",
  ],
  reason_exit: [
    "System: Target Achieved",
    "System: Stoploss Hit",
    "Emotional: Sold in Panic",
    "Emotional: Sold in Fear",
    "Emotional: Sold on Someone's Tip",
  ],
  last_remark: [
    "Executed Well",
    "Half Hearted",
    "Not Confident",
    "Out of System",
  ],
};

export const INITIAL_LIBRARY_TOPICS: string[] = [
  "Risk",
  "System",
  "Mindset",
  "Chart Examples",
  "Courses PDF",
  "Inbox",
  "Archive",
];

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

export function calculatePositionSize(
  capital: number,
  riskPercentDecimal: number,
  fixedRiskRs: number | null,
  entryPrice: number | null,
  stopLoss: number | null,
  targetPrice: number | null = null,
): JournalCalcResult {
  const cap = Number.isFinite(capital) && capital > 0 ? capital : 0;
  const rp = Number.isFinite(riskPercentDecimal) && riskPercentDecimal > 0 ? riskPercentDecimal : 0;
  const riskRsUsed =
    fixedRiskRs !== null && Number.isFinite(fixedRiskRs) && fixedRiskRs > 0
      ? round2(fixedRiskRs)
      : round2(cap * rp);

  if (
    entryPrice === null ||
    stopLoss === null ||
    !Number.isFinite(entryPrice) ||
    !Number.isFinite(stopLoss) ||
    entryPrice <= 0
  ) {
    return {
      risk_rs_used: riskRsUsed,
      loss_per_share: null,
      quantity: null,
      exposure_rs: null,
      real_risk_rs: null,
      exposure_percent: null,
      rr_planned: null,
      check_status: "error",
      check_text: "Enter valid Entry Price and Stop Loss",
    };
  }

  const lossPerShare = entryPrice - stopLoss;
  if (lossPerShare <= 0) {
    return {
      risk_rs_used: riskRsUsed,
      loss_per_share: Math.round(lossPerShare * 10000) / 10000,
      quantity: null,
      exposure_rs: null,
      real_risk_rs: null,
      exposure_percent: null,
      rr_planned: null,
      check_status: "error",
      check_text: "Stop loss must be below entry",
    };
  }

  const quantity = Math.max(0, Math.floor(riskRsUsed / lossPerShare));
  const exposureRs = round2(quantity * entryPrice);
  const realRiskRs = round2(quantity * lossPerShare);
  const exposurePercent = cap > 0 ? (exposureRs / cap) * 100 : null;
  const rrPlanned =
    targetPrice !== null && Number.isFinite(targetPrice)
      ? (targetPrice - entryPrice) / lossPerShare
      : null;

  if (cap > 0 && exposureRs > cap) {
    return {
      risk_rs_used: riskRsUsed,
      loss_per_share: Math.round(lossPerShare * 10000) / 10000,
      quantity,
      exposure_rs: exposureRs,
      real_risk_rs: realRiskRs,
      exposure_percent: exposurePercent,
      rr_planned: rrPlanned,
      check_status: "too_big",
      check_text: "TOO BIG: reduce Qty",
    };
  }

  return {
    risk_rs_used: riskRsUsed,
    loss_per_share: Math.round(lossPerShare * 10000) / 10000,
    quantity,
    exposure_rs: exposureRs,
    real_risk_rs: realRiskRs,
    exposure_percent: exposurePercent,
    rr_planned: rrPlanned,
    check_status: "ok",
    check_text: "OK",
  };
}

export function computeTradeMetrics(
  capital: number,
  trade: JournalTradeRecord,
  mistakeCount = 0,
): JournalTradeView {
  const cap = Number.isFinite(capital) && capital > 0 ? capital : 0;
  const qty = Number.isFinite(trade.qty) && trade.qty > 0 ? Math.floor(trade.qty) : 0;
  const entry = Number.isFinite(trade.entry_price) ? trade.entry_price : 0;
  const stop = Number.isFinite(trade.stop_loss) ? trade.stop_loss : 0;
  const target = trade.target !== null && Number.isFinite(trade.target) ? trade.target : null;
  const exit = trade.exit_price !== null && Number.isFinite(trade.exit_price) && trade.exit_price > 0
    ? trade.exit_price
    : null;
  const cur = trade.current_price !== null && Number.isFinite(trade.current_price) && trade.current_price > 0
    ? trade.current_price
    : null;
  const charges = Number.isFinite(trade.charges_rs) && trade.charges_rs >= 0 ? trade.charges_rs : 0;

  let status: "OPEN" | "CLOSED" | "" = "";
  if (entry > 0) {
    status = exit !== null ? "CLOSED" : "OPEN";
  }

  const exposure = round2(qty * entry);
  const proceeds = exit !== null ? round2(exit * qty) : null;
  const riskIfStopHit = round2((entry - stop) * qty);
  const riskPercentOfCapital = cap > 0 ? (riskIfStopHit / cap) * 100 : null;

  let pnlRs: number | null = null;
  if (exit !== null) {
    pnlRs = round2((exit - entry) * qty - charges);
  } else if (cur !== null) {
    pnlRs = round2((cur - entry) * qty - charges);
  }

  const returnPercent = exposure > 0 && pnlRs !== null ? (pnlRs / exposure) * 100 : null;

  const lossPerShare = entry - stop;
  const rrPlanned = target !== null && lossPerShare > 0 ? (target - entry) / lossPerShare : null;

  const isNegRemark = NEGATIVE_REMARKS.has((trade.last_remark ?? "").trim());
  const needsMistakeFlag =
    status === "CLOSED" &&
    mistakeCount === 0 &&
    ((pnlRs !== null && pnlRs < 0) || isNegRemark);

  return {
    ...trade,
    status,
    exposure,
    proceeds,
    risk_if_stop_hit: riskIfStopHit,
    risk_percent_of_capital: riskPercentOfCapital,
    pnl_rs: pnlRs,
    return_percent: returnPercent,
    rr_planned: rrPlanned,
    running_total_closed_pnl: null,
    mistake_count: mistakeCount,
    needs_mistake_flag: needsMistakeFlag,
  };
}

export function enrichTradesWithRunningTotal(
  capital: number,
  trades: JournalTradeRecord[],
  mistakes: JournalMistakeRecord[],
): JournalTradeView[] {
  const mistakeCounts = new Map<number, number>();
  for (const m of mistakes) {
    if (m.trade_no !== null) {
      mistakeCounts.set(m.trade_no, (mistakeCounts.get(m.trade_no) ?? 0) + 1);
    }
  }

  const sortedAsc = [...trades].sort((a, b) => a.trade_no - b.trade_no);
  let running = 0;
  return sortedAsc.map((raw) => {
    const view = computeTradeMetrics(capital, raw, mistakeCounts.get(raw.trade_no) ?? 0);
    if (view.status === "CLOSED" && view.pnl_rs !== null) {
      running = round2(running + view.pnl_rs);
      view.running_total_closed_pnl = running;
    } else {
      view.running_total_closed_pnl = null;
    }
    return view;
  });
}

function buildBuckets(
  tradesAsc: JournalTradeView[],
  orderedActiveNames: string[],
  extract: (t: JournalTradeView) => string,
  closedOnly = false,
): JournalSummaryBucket[] {
  const counts = new Map<string, number>();
  const totals = new Map<string, number>();
  const extras: string[] = [];

  for (const name of orderedActiveNames) {
    counts.set(name, 0);
    totals.set(name, 0);
  }

  for (const t of tradesAsc) {
    if (closedOnly && t.status !== "CLOSED") continue;
    const key = extract(t);
    if (!key) continue;
    if (!counts.has(key)) {
      counts.set(key, 0);
      totals.set(key, 0);
      extras.push(key);
    }
    counts.set(key, (counts.get(key) ?? 0) + 1);
    if (t.pnl_rs !== null) {
      totals.set(key, round2((totals.get(key) ?? 0) + t.pnl_rs));
    }
  }

  return [...orderedActiveNames, ...extras].map((name) => ({
    name,
    trades: counts.get(name) ?? 0,
    total_pnl_rs: round2(totals.get(name) ?? 0),
  }));
}

export function computeJournalSummary(
  settings: JournalSettings,
  enrichedAsc: JournalTradeView[],
  lists: JournalLists,
): JournalSummaryData {
  const cap = Number.isFinite(settings.capital) && settings.capital > 0 ? settings.capital : 0;
  const closed = enrichedAsc.filter((t) => t.status === "CLOSED");
  const opened = enrichedAsc.filter((t) => t.status === "OPEN");

  const closedPnl = round2(
    closed.reduce((acc, t) => acc + (t.pnl_rs ?? 0), 0),
  );
  const openPnl = round2(
    opened.reduce((acc, t) => acc + (t.pnl_rs ?? 0), 0),
  );
  const totalPnl = round2(closedPnl + openPnl);
  const returnOnCapitalPercent = cap > 0 ? (totalPnl / cap) * 100 : null;
  const totalInvestment = round2(enrichedAsc.reduce((acc, t) => acc + t.exposure, 0));
  const totalProceeds = round2(closed.reduce((acc, t) => acc + (t.proceeds ?? 0), 0));

  const closedPnls = closed.map((t) => t.pnl_rs).filter((v): v is number => v !== null);
  const wins = closedPnls.filter((v) => v > 0);
  const losses = closedPnls.filter((v) => v < 0);

  const winRatePercent = closed.length > 0 ? (wins.length / closed.length) * 100 : null;
  const avgWinRs = wins.length > 0 ? round2(wins.reduce((a, b) => a + b, 0) / wins.length) : null;
  const avgLossRs = losses.length > 0 ? round2(losses.reduce((a, b) => a + b, 0) / losses.length) : null;
  const avgPnlRs = closedPnls.length > 0 ? round2(closedPnls.reduce((a, b) => a + b, 0) / closedPnls.length) : null;
  const grossWin = wins.reduce((a, b) => a + b, 0);
  const grossLossAbs = Math.abs(losses.reduce((a, b) => a + b, 0));
  const profitFactor = grossLossAbs > 0 ? round2(grossWin / grossLossAbs) : null;

  const activeNames = (k: keyof JournalLists) =>
    lists[k].filter((x) => x.is_active).map((x) => x.value);

  const equityCurve = closed
    .filter((t) => t.running_total_closed_pnl !== null)
    .map((t) => ({
      trade_no: t.trade_no,
      stock: t.stock,
      sell_date: t.sell_date,
      pnl_rs: t.pnl_rs,
      running_total_closed_pnl: t.running_total_closed_pnl ?? 0,
    }));

  const monthMap = new Map<string, { month: string; trades: number; wins: number; losses: number; total_pnl_rs: number }>();
  for (const t of enrichedAsc) {
    if (t.pnl_rs === null) continue;
    const rawDate = (t.sell_date || t.buy_date || "").slice(0, 7);
    if (!/^\d{4}-\d{2}$/.test(rawDate)) continue;
    const prev = monthMap.get(rawDate) ?? { month: rawDate, trades: 0, wins: 0, losses: 0, total_pnl_rs: 0 };
    prev.trades += 1;
    if (t.pnl_rs > 0) prev.wins += 1;
    else if (t.pnl_rs < 0) prev.losses += 1;
    prev.total_pnl_rs = round2(prev.total_pnl_rs + t.pnl_rs);
    monthMap.set(rawDate, prev);
  }

  return {
    account: {
      startup_capital: round2(cap),
      closed_pnl: closedPnl,
      open_pnl: openPnl,
      total_pnl: totalPnl,
      return_on_capital_percent: returnOnCapitalPercent,
      total_investment_rs: totalInvestment,
      total_proceeds_rs: totalProceeds,
    },
    quality: {
      total_trades: enrichedAsc.length,
      trades_closed: closed.length,
      trades_open: opened.length,
      winning_trades: wins.length,
      losing_trades: losses.length,
      win_rate_percent: winRatePercent,
      avg_win_rs: avgWinRs,
      avg_loss_rs: avgLossRs,
      avg_pnl_rs: avgPnlRs,
      profit_factor: profitFactor,
    },
    tables: {
      system_vs_emotional: buildBuckets(enrichedAsc, ["System", "Emotional"], (t) => {
        const r = (t.reason_enter || "").trim();
        if (r.startsWith("System")) return "System";
        if (r.startsWith("Emotional")) return "Emotional";
        return "";
      }),
      trading_style: buildBuckets(enrichedAsc, activeNames("trading_style"), (t) => t.trading_style || ""),
      last_remark: buildBuckets(enrichedAsc, activeNames("last_remark"), (t) => t.last_remark || "", true),
      confidence_meter: buildBuckets(enrichedAsc, ["0", "1", "2", "3", "4", "5"], (t) =>
        Number.isInteger(t.confidence) ? String(t.confidence) : "",
      ),
      reason_to_exit: buildBuckets(enrichedAsc, activeNames("reason_exit"), (t) => t.reason_exit || ""),
      reason_to_enter: buildBuckets(enrichedAsc, activeNames("reason_enter"), (t) => t.reason_enter || ""),
    },
    equity_curve: equityCurve,
    monthly_performance: Array.from(monthMap.values()).sort((a, b) => a.month.localeCompare(b.month)),
  };
}

export function validateTradeInput(input: Partial<JournalTradeInput>): Record<string, string> {
  const err: Record<string, string> = {};
  if (!input.stock || !input.stock.trim()) {
    err.stock = "Stock symbol is required.";
  }
  if (!input.buy_date || !/^\d{4}-\d{2}-\d{2}$/.test(input.buy_date)) {
    err.buy_date = "Valid Buy Date is required.";
  }
  if (input.sell_date) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(input.sell_date)) {
      err.sell_date = "Sell Date must be a valid date.";
    } else if (input.buy_date && /^\d{4}-\d{2}-\d{2}$/.test(input.buy_date) && input.sell_date < input.buy_date) {
      err.sell_date = "Sell Date cannot be earlier than Buy Date.";
    }
  }
  if (input.entry_price === undefined || !Number.isFinite(input.entry_price) || input.entry_price <= 0) {
    err.entry_price = "Entry Price must be greater than 0.";
  }
  if (input.stop_loss === undefined || !Number.isFinite(input.stop_loss) || input.stop_loss <= 0) {
    err.stop_loss = "Stop Loss must be greater than 0.";
  } else if (input.entry_price !== undefined && Number.isFinite(input.entry_price) && input.stop_loss >= input.entry_price) {
    err.stop_loss = "Stop Loss must be below Entry Price.";
  }
  if (input.qty === undefined || !Number.isFinite(input.qty) || !Number.isInteger(input.qty) || input.qty < 1) {
    err.qty = "Quantity must be a whole number greater than 0.";
  }
  if (
    input.confidence === undefined ||
    !Number.isInteger(input.confidence) ||
    input.confidence < 0 ||
    input.confidence > 5
  ) {
    err.confidence = "Confidence must be between 0 and 5.";
  }
  if (input.charges_rs !== undefined && (!Number.isFinite(input.charges_rs) || input.charges_rs < 0)) {
    err.charges_rs = "Charges cannot be negative.";
  }
  if (input.exit_price !== null && input.exit_price !== undefined) {
    if (!Number.isFinite(input.exit_price) || input.exit_price <= 0) {
      err.exit_price = "Exit Price must be greater than 0 when provided.";
    }
  }
  if (input.current_price !== null && input.current_price !== undefined) {
    if (!Number.isFinite(input.current_price) || input.current_price <= 0) {
      err.current_price = "Current Price must be greater than 0 when provided.";
    }
  }
  return err;
}

export function formatRs(value: number | null | undefined, signed = false, decimals = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const abs = Math.abs(value);
  const formatted = abs.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  if (value < 0) return `-Rs ${formatted}`;
  if (signed && value > 0) return `+Rs ${formatted}`;
  return `Rs ${formatted}`;
}

export function formatPctVal(value: number | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return `${value.toFixed(decimals)}%`;
}

export function formatJournalDate(isoDate: string | null | undefined): string {
  if (!isoDate) return "—";
  const m = isoDate.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return isoDate;
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const monthIdx = Number(m[2]) - 1;
  return `${m[3]}-${months[monthIdx] ?? m[2]}-${m[1]}`;
}

export function todayPktDateInput(): string {
  const now = new Date();
  const utcMs = now.getTime() + now.getTimezoneOffset() * 60000;
  const pkt = new Date(utcMs + 5 * 3600000);
  const y = pkt.getFullYear();
  const m = String(pkt.getMonth() + 1).padStart(2, "0");
  const d = String(pkt.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}
