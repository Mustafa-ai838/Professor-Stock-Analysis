export type JournalListName =
  | "trading_style"
  | "reason_enter"
  | "reason_exit"
  | "last_remark";

export type JournalSectionId =
  | "part1"
  | "part2"
  | "charts"
  | "mistakes"
  | "summary"
  | "calculator"
  | "library"
  | "lists"
  | "help";

export interface JournalSettings {
  capital: number;
  risk_percent: number; // stored as decimal fraction, e.g. 0.01 = 1%
  fixed_risk_rs: number | null;
  updated_at: string | null;
}

export interface JournalListOption {
  id: number;
  list_name: JournalListName;
  value: string;
  sort_order: number;
  is_active: boolean;
}

export type JournalLists = Record<JournalListName, JournalListOption[]>;

export interface JournalTradeInput {
  buy_date: string;
  sell_date: string | null;
  stock: string;
  sector: string;
  trading_style: string;
  reason_enter: string;
  confidence: number;
  qty: number;
  entry_price: number;
  stop_loss: number;
  target: number | null;
  exit_price: number | null;
  reason_exit: string | null;
  current_price: number | null;
  charges_rs: number;
  last_remark?: string | null;
  note?: string | null;
  entry_chart?: string | null;
  exit_chart?: string | null;
  entry_chart_name?: string | null;
  exit_chart_name?: string | null;
}

export interface JournalTradeRecord extends JournalTradeInput {
  id: number;
  trade_no: number;
  created_at: string;
  updated_at: string;
}

export interface JournalTradeView extends JournalTradeRecord {
  status: "OPEN" | "CLOSED" | "";
  exposure: number;
  proceeds: number | null;
  risk_if_stop_hit: number;
  risk_percent_of_capital: number | null; // percentage value, e.g. 1.0 = 1%
  pnl_rs: number | null;
  return_percent: number | null; // percentage value, e.g. 8.333333... = 8.33%
  rr_planned: number | null;
  running_total_closed_pnl: number | null;
  mistake_count: number;
  needs_mistake_flag: boolean;
}

export interface JournalMistakeRecord {
  id: number;
  sr_no: number;
  trade_no: number | null;
  mistake: string;
  learning: string;
  created_at: string;
}

export interface JournalMistakeView extends JournalMistakeRecord {
  stock: string | null;
}

export interface JournalLibraryTopic {
  id: number;
  topic: string;
  folder_link: string | null;
  note: string | null;
  sort_order: number;
  is_archived: boolean;
}

export interface JournalLibraryResource {
  id: number;
  file_name: string;
  topic: string;
  key_point: string;
  priority: string;
  last_read: string | null;
  file_link: string | null;
  notes: string | null;
  is_archived: boolean;
  created_at: string;
  updated_at: string;
}

export interface JournalCalcResult {
  risk_rs_used: number;
  loss_per_share: number | null;
  quantity: number | null;
  exposure_rs: number | null;
  real_risk_rs: number | null;
  exposure_percent: number | null; // percentage value, e.g. 15 = 15%
  rr_planned: number | null;
  check_status: "ok" | "too_big" | "error";
  check_text: string;
}

export interface JournalSummaryBucket {
  name: string;
  trades: number;
  total_pnl_rs: number;
}

export interface JournalSummaryData {
  account: {
    startup_capital: number;
    closed_pnl: number;
    open_pnl: number;
    total_pnl: number;
    return_on_capital_percent: number | null; // e.g. 1.25 = 1.25%
    total_investment_rs: number;
    total_proceeds_rs: number;
  };
  quality: {
    total_trades: number;
    trades_closed: number;
    trades_open: number;
    winning_trades: number;
    losing_trades: number;
    win_rate_percent: number | null; // e.g. 100 = 100%
    avg_win_rs: number | null;
    avg_loss_rs: number | null;
    avg_pnl_rs: number | null;
    profit_factor: number | null;
  };
  tables: {
    system_vs_emotional: JournalSummaryBucket[];
    trading_style: JournalSummaryBucket[];
    last_remark: JournalSummaryBucket[];
    confidence_meter: JournalSummaryBucket[];
    reason_to_exit: JournalSummaryBucket[];
    reason_to_enter: JournalSummaryBucket[];
  };
  equity_curve: Array<{
    trade_no: number;
    stock: string;
    sell_date: string | null;
    pnl_rs: number | null;
    running_total_closed_pnl: number;
  }>;
  monthly_performance: Array<{
    month: string;
    trades: number;
    wins: number;
    losses: number;
    total_pnl_rs: number;
  }>;
}

export interface JournalCalculatorPrefill {
  stock: string;
  entryPrice: string;
  stopLoss: string;
  target: string;
  qty: string;
}
