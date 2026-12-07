export const DEFAULT_CHART_SYMBOL = "KSE100";
export const DEFAULT_CHART_DISPLAY_SYMBOL = "KSE-100";
export const DEFAULT_CHART_NAME = "KSE-100 Index";
export const DEFAULT_CHART_SECTOR = "Market Index";

export const SETTINGS_VERSION = 3;
export const DEFAULT_RSI_HEIGHT_RATIO = 0.35;
export type OpenChartWithOption = "kse100" | "last";
export const DEFAULT_OPEN_CHART_WITH: OpenChartWithOption = "kse100";

export function isKse100Symbol(symbol: string | null | undefined): boolean {
  if (!symbol) return false;
  const upper = symbol.trim().toUpperCase();
  return upper === "KSE100" || upper === "KSE-100";
}

export function formatChartDisplaySymbol(symbol: string): string {
  return isKse100Symbol(symbol) ? DEFAULT_CHART_DISPLAY_SYMBOL : symbol.toUpperCase();
}
