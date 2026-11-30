import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Plus, Search, Trash2 } from "lucide-react";
import { ApiError, api } from "../services/api";
import type { BatchQuoteItem, Stock } from "../types";
import { DataFreshness, ErrorState, LoadingState, PageHeading, Panel, StockTable } from "../components/ui";
import { formatTimeHHMM, mergeStockQuotes, useMarketSchedule, usePolling } from "../hooks/usePolling";

type WatchlistRow = Stock & { unsaved?: boolean };

export function Watchlist() {
  const schedule = useMarketSchedule();
  const [stocks, setStocks] = useState<WatchlistRow[]>([]);
  const stocksRef = useRef<WatchlistRow[]>([]);
  stocksRef.current = stocks;
  const loadSeqRef = useRef(0);
  const authToken = localStorage.getItem("psa_token") ?? "";

  const [query, setQuery] = useState("");
  const [sector, setSector] = useState("All Sectors");
  const [suggestions, setSuggestions] = useState<Stock[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [refreshError, setRefreshError] = useState("");
  const [message, setMessage] = useState("");
  const [lastUpdated, setLastUpdated] = useState("");
  const [freshnessStatus, setFreshnessStatus] = useState("DATA UNAVAILABLE");
  const [dataSource, setDataSource] = useState("PSX_LENS");
  const [unavailableSymbols, setUnavailableSymbols] = useState<string[]>([]);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    try {
      const data = await api.watchlist();
      if (loadSeqRef.current !== seq) return;
      setStocks((prev) => {
        const unsaved = prev.filter((item) => item.unsaved);
        const loaded = data.items ?? [];
        const loadedSet = new Set(loaded.map((s) => s.symbol.toUpperCase()));
        return [...loaded, ...unsaved.filter((u) => !loadedSet.has(u.symbol.toUpperCase()))];
      });
      setUnavailableSymbols(data.unavailable_symbols ?? []);
      setLastUpdated(data.last_updated ?? new Date().toISOString());
      setFreshnessStatus(data.freshness_status ?? "DELAYED");
      setDataSource(data.data_source);
      setError("");
      setRefreshError("");
    } catch (cause) {
      if (loadSeqRef.current !== seq) return;
      setError(cause instanceof Error ? cause.message : "Could not load your watchlist.");
    } finally {
      if (loadSeqRef.current === seq) setLoading(false);
    }
  }, []);

  useEffect(() => {
    setLoading(true);
    void load();
  }, [load, authToken]);

  // Refreshes update quotes for ALL site symbols in ONE batched request; refreshes never overwrite watchlist membership
  const refreshQuotes = useCallback(async () => {
    const current = stocksRef.current;
    if (current.length === 0) return;
    try {
      const batch = await api.quotes();
      const bySym = new Map<string, BatchQuoteItem>(
        (batch.items ?? []).map((q) => [q.symbol.toUpperCase(), q]),
      );
      const missingSet = new Set((batch.missing_symbols ?? []).map((s) => s.toUpperCase()));
      setStocks((prev) => mergeStockQuotes(prev, bySym, missingSet, true));
      setLastUpdated(batch.last_updated ?? new Date().toISOString());
      setFreshnessStatus(batch.freshness_status ?? "DELAYED");
      setDataSource(batch.data_source);
      setRefreshError("");
    } catch {
      setRefreshError(`Could not refresh (${formatTimeHHMM()})`);
    }
  }, []);

  usePolling(refreshQuotes);

  useEffect(() => {
    if (!query.trim()) { setSuggestions([]); return; }
    let active = true;
    api.stocks(query.trim()).then((data) => { if (active) setSuggestions(data.items.slice(0, 5)); }).catch((cause: Error) => { if (active) setError(cause.message); });
    return () => { active = false; };
  }, [query]);
  const sectors = useMemo(() => Array.from(new Set(stocks.map((stock) => stock.sector))).sort(), [stocks]);
  const visibleStocks = useMemo(() => sector === "All Sectors" ? stocks : stocks.filter((stock) => stock.sector === sector), [stocks, sector]);

  async function add(symbol: string) {
    const normalized = symbol.trim().toUpperCase();
    if (!normalized) return;
    setError("");
    setMessage("");
    if (stocksRef.current.some((s) => s.symbol.toUpperCase() === normalized)) {
      setMessage(`${normalized} is already in your watchlist.`);
      setQuery("");
      setSuggestions([]);
      return;
    }
    const preview = suggestions.find((s) => s.symbol.toUpperCase() === normalized);
    try {
      const result = await api.addWatchlist(normalized);
      let addedStock: Stock | undefined = result.stock;
      if (!addedStock) {
        try {
          addedStock = await api.stock(normalized);
        } catch {
          addedStock = preview;
        }
      }
      if (addedStock) {
        const saved = { ...addedStock, unsaved: false };
        setStocks((prev) => {
          const idx = prev.findIndex((s) => s.symbol.toUpperCase() === normalized);
          if (idx >= 0) return prev.map((s, i) => (i === idx ? saved : s));
          return [...prev, saved];
        });
      }
      setMessage(result.message);
      setQuery("");
      setSuggestions([]);
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        setMessage(`${normalized} is already in your watchlist.`);
        setQuery("");
        setSuggestions([]);
        return;
      }
      const errMsg = cause instanceof Error ? cause.message : "Could not add this stock.";
      if (!(cause instanceof ApiError && cause.status === 404) && preview) {
        setStocks((prev) =>
          prev.some((s) => s.symbol.toUpperCase() === normalized)
            ? prev
            : [...prev, { ...preview, unsaved: true }],
        );
        setError(`Database save failed for ${normalized}: ${errMsg}`);
      } else {
        setError(errMsg);
      }
    }
  }

  async function remove(symbol: string) {
    const normalized = symbol.trim().toUpperCase();
    setError("");
    setMessage("");
    const localItem = stocksRef.current.find((s) => s.symbol.toUpperCase() === normalized);
    if (localItem?.unsaved) {
      setStocks((prev) => prev.filter((s) => s.symbol.toUpperCase() !== normalized));
      setMessage(`${normalized} removed.`);
      return;
    }
    try {
      const result = await api.removeWatchlist(normalized);
      setStocks((prev) => prev.filter((s) => s.symbol.toUpperCase() !== normalized));
      setMessage(result.message);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not remove this stock.");
    }
  }

  return (
    <>
      <PageHeading title="My Watchlist" description="Track saved PSX symbols using delayed market quotes." action={<div className="add-stock-field"><label className="field-control"><Search size={15} /><input placeholder="Find a stock…" value={query} onChange={(event) => setQuery(event.target.value)} /></label>{query && suggestions.length > 0 && <div className="suggestion-list">{suggestions.map((stock) => <button key={stock.symbol} onClick={() => add(stock.symbol)}><span><b>{stock.symbol}</b><small>{stock.name}</small></span><Plus size={16} /></button>)}</div>}</div>} />
      <DataFreshness source={(error || refreshError) && !stocks.length ? "UNAVAILABLE" : dataSource} status={(error || refreshError) && !loading ? (stocks.length ? "STALE" : "UNAVAILABLE") : freshnessStatus} lastUpdated={lastUpdated} />
      <div className="notice-banner"><span className="notice-dot" /><span>Watchlist symbols are saved in the database per user and quotes are refreshed in one batched request{!schedule.marketIsOpen ? " (market closed)." : "."}</span></div>
      {unavailableSymbols.length > 0 && <div className="notice-banner stale"><span className="notice-dot" /><span>Quotes unavailable for: {unavailableSymbols.join(", ")}</span></div>}
      {message && <div className="success-message">{message}</div>}
      {(error || refreshError) && <ErrorState message={refreshError || (stocks.length ? `Showing previous watchlist. ${error}` : error)} retry={error ? load : refreshQuotes} />}
      <Panel title={`${visibleStocks.length} of ${stocks.length} stocks · Last updated: ${lastUpdated ? formatTimeHHMM(lastUpdated) : "--:--"} PKT`} className="watchlist-panel" action={<select aria-label="Filter watchlist by sector" value={sector} onChange={(event) => setSector(event.target.value)}><option>All Sectors</option>{sectors.map((item) => <option key={item}>{item}</option>)}</select>}>
        {loading ? <LoadingState label="Loading saved watchlist…" /> :
          <StockTable stocks={visibleStocks} action={(stock) => <button className="icon-button danger-action" title={`Remove ${stock.symbol}`} aria-label={`Remove ${stock.symbol}`} onClick={() => remove(stock.symbol)}><Trash2 size={15} /></button>} />}
      </Panel>
    </>
  );
}
