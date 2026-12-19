export type FreshnessStatus =
  | "LIVE"
  | "DELAYED"
  | "STALE"
  | "MARKET CLOSED"
  | "DATA UNAVAILABLE"
  | "UNAVAILABLE"
  | "FRESH"
  | "DEMO";

export interface Stock {
  symbol: string;
  name: string;
  sector: string;
  price: number;
  change?: number | null;
  change_pct: number;
  volume: number | null;
  market_cap: number | null;
  dividend_yield: number | null;
  pe_ratio?: number | null;
  eps?: number | null;
  high_52w?: number | null;
  low_52w?: number | null;
  updated_at?: string | null;
  last_traded?: string | null;
  freshness_status?: FreshnessStatus;
  cache_status?: string;
  period_change_pct?: number;
  rsi_daily?: number | null;
  rsi_weekly?: number | null;
  rsi_monthly?: number | null;
  rsi?: number | null;
  timeframe?: "daily" | "weekly" | "monthly" | string;
  spot_price?: number;
  daily_price?: number;
  weekly_price?: number;
  monthly_price?: number;
  latest_dividend?: number | null;
  trailing_12m_dps?: number | null;
  last_dividend_amount?: number | null;
  last_dividend_date?: string | null;
  last_dividend_note?: string | null;
  next_dividend_amount?: number | null;
  next_dividend_date?: string | null;
  next_dividend_note?: string | null;
  last_earning_date?: string | null;
  last_earning_note?: string | null;
  next_earning_date?: string | null;
  next_earning_note?: string | null;
  is_favorite?: boolean;
  no_data?: boolean;
  data_source: string;
}

export interface PricePoint {
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface Sector {
  name: string;
  change_pct: number;
  stock_count: number;
  top_stocks: Stock[];
  worst_stocks: Stock[];
}

export interface MarketOverview {
  index: { name: string; value: number | null; change: number | null; change_pct: number | null };
  indices?: { index_id: string; name: string; value: number | null; change: number | null; change_pct: number | null }[];
  market_volume: number | null;
  market_value: number | null;
  market_cap: number | null;
  total_trades: number | null;
  traded_symbols: number | null;
  advances: number | null;
  declines: number | null;
  unchanged?: number;
  stocks: Stock[];
  gainers: Stock[];
  losers: Stock[];
  active: Stock[];
  sectors: Sector[];
  data_source: string;
  last_updated: string | null;
  freshness_status?: FreshnessStatus;
  data_source_unavailable?: boolean;
  cache_status?: string;
  market_status?: string;
  market_state?: string | null;
  session_date?: string | null;
}

export interface HistoryDataQuality {
  duplicates_removed?: number;
  weekend_filtered?: number;
  ohlc_normalized?: number;
  reconciled_sessions?: string[];
  missing_recent_sessions?: string[];
  adjustment_policy?: string;
  intraday_source?: string;
  session_anchoring?: string;
  tick_count?: number;
  valid_session_ticks?: number;
  dropped_off_session?: number;
  days_covered?: number;
  sparse_days?: number;
  complete_candles?: number;
  single_tick_candles?: number;
  flat_ohlc_candles?: number;
  expected_session_buckets?: number;
  missing_session_buckets?: number;
  coverage_pct?: number;
  partial_coverage?: boolean;
  earliest_tick?: string | null;
  latest_tick?: string | null;
}

export interface HistoryResponse {
  symbol: string;
  range: string;
  data_source: string;
  last_updated: string | null;
  last_session?: string | null;
  last_session_volume?: number | null;
  omitted_bars?: number;
  high_low_note?: string | null;
  no_data?: boolean;
  message?: string | null;
  freshness_status?: FreshnessStatus;
  cache_status?: string;
  data_quality?: HistoryDataQuality | null;
  items: PricePoint[];
}

export interface StockDetail extends Stock {
  open: number | null;
  high: number | null;
  low: number | null;
  previous_close: number | null;
  rsi: number | null;
  sma20: number | null;
  change: number | null;
  company_description?: string | null;
  company_website?: string | null;
  market_status?: string | null;
}

export interface MarketHoursConfig {
  timezone: string;
  open: string;
  close: string;
  friday_close?: string;
  friday_break_start?: string;
  friday_break_end?: string;
  trading_days: number[];
}

export interface HealthStatus {
  status: string;
  site?: { status: string };
  database?: { status: string; backend?: string; persistent?: boolean; detail?: string };
  data_source_health?: { status: string; source?: string; detail?: string };
  data_source_unavailable?: boolean;
  data_source: string;
  market_data_status?: string;
  market_status?: string;
  market_is_open?: boolean;
  market_hours?: MarketHoursConfig;
  last_updated: string | null;
  checked_at?: string | null;
  last_price_update?: string | null;
  last_daily_update?: string | null;
  last_daily_as_of?: string | null;
  last_success_time?: string | null;
  history_last_date?: string | null;
  last_daily_status?: string | null;
  last_daily_error?: string | null;
  last_db_keepalive?: string | null;
  frontend_poll_interval_seconds: number;
  storage_backend?: string;
  storage_persistent?: boolean;
}

export interface WatchlistGroup {
  id: number;
  name: string;
  sort_order: number;
  symbols: string[];
  created_at: string;
}

export interface PriceAlertItem {
  id: number;
  symbol: string;
  condition: "above" | "below";
  target_price: number;
  note?: string | null;
  is_active: boolean;
  created_at: string;
}

export interface UserPreferencesPayload {
  settings_version: number;
  currency: string;
  email_alerts: boolean;
  chart_settings?: string;
  favorite_sectors: string[];
  favorite_stocks: string[];
  sector_returns_settings: {
    settingsVersion?: number;
    kingsOnly: boolean;
    topN: "3" | "5" | "all";
    updatedAt?: number;
  };
  app_settings: {
    settingsVersion?: number;
    openChartWith: "kse100" | "last";
    lastViewedSymbol: string;
    lastSector: string;
  };
  updated_at?: string | null;
  storage_backend?: string;
  storage_persistent?: boolean;
  local_only?: boolean;
  account?: string;
  message?: string;
}

export interface BatchQuoteItem {
  symbol: string;
  price: number;
  change?: number | null;
  change_pct: number;
  volume?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  previous_close?: number | null;
  high_52w?: number | null;
  low_52w?: number | null;
  last_traded?: string | null;
  updated_at?: string | null;
  freshness_status?: FreshnessStatus;
  data_source?: string;
}

export interface BatchQuotesResponse {
  items: BatchQuoteItem[];
  missing_symbols?: string[];
  total_catalog?: number;
  data_source: string;
  market_status?: string;
  market_is_open?: boolean;
  last_updated?: string | null;
  checked_at?: string | null;
  freshness_status?: FreshnessStatus;
  data_source_unavailable?: boolean;
  cache_status?: string;
}

export interface ScreenerResponse {
  items: Stock[];
  total: number;
  timeframe?: "daily" | "weekly" | "monthly" | string;
  sectors?: string[];
  data_source: string;
  last_updated?: string;
  freshness_status?: FreshnessStatus;
  cache_status?: string;
  dividend_status?: string;
  dividend_note?: string | null;
  unsupported_filters?: string[];
}

export interface SectorReturnStockBreakdown {
  symbol: string;
  return_pct: number | null;
  is_king?: boolean;
  size_label?: string;
  size_method?: string;
}

export interface SectorReturnTile {
  sector: string;
  color: string;
  text_color: string;
  return_pct: number | null;
  kings_return_pct: number | null;
  all_return_pct: number | null;
  valid_count: number;
  total_kings?: number;
  all_valid_count?: number;
  total_count: number;
  stocks: SectorReturnStockBreakdown[];
}

export interface SectorReturnColumn {
  id: string;
  label: string;
  kse100_return_pct: number | null;
  sectors: SectorReturnTile[];
}

export interface SectorReturnGrid {
  periods: string[];
  columns: SectorReturnColumn[];
}

export interface SectorKingBlock {
  sector: string;
  color: string;
  text_color: string;
  site_sectors: string[];
  periods: string[];
  median_returns: Array<number | null>;
  all_median_returns: Array<number | null>;
  stocks: Array<{ symbol: string; returns: Array<number | null> }>;
  kings: string[];
  others: string[];
  excluded: Array<{ symbol: string; reason: string; method: string }>;
  calculated_at: string | null;
  method: string | null;
  size_basis: Record<string, { value: number; label: string; method: string }>;
}

export interface SectorSplitEvent {
  symbol: string;
  date: string;
  prev_close: number;
  close: number;
  drop_pct: number;
  factor: number;
}

export interface SectorReturnsResponse {
  as_of: string;
  as_of_timestamp?: string | null;
  history_last_date?: string | null;
  is_live?: boolean;
  market_is_open?: boolean;
  calculated_at?: string | null;
  method_summary?: string;
  first_date: string | null;
  stock_count: number;
  total_configured: number;
  missing_stocks: string[];
  partial_stocks: Array<{
    symbol: string;
    sector: string;
    first_date?: string;
    last_date?: string;
    source?: string;
    status?: string;
  }>;
  kse100_first_date: string | null;
  kse100_daily_first: string | null;
  split_events: SectorSplitEvent[];
  pre_adjusted_splits: Array<{ symbol: string; date: string; ratio: string; factor: number }>;
  legend: Array<{
    sector: string;
    color: string;
    text_color: string;
    stocks: string[];
    kings?: string[];
    others?: string[];
    site_sectors: string[];
  }>;
  yearly: SectorReturnGrid;
  half_yearly: SectorReturnGrid;
  quarterly: SectorReturnGrid;
  sector_kings: SectorKingBlock[];
}
