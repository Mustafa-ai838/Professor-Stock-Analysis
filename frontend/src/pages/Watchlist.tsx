import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Bell, FolderPlus, Plus, Search, Star, Trash2 } from "lucide-react";
import { ApiError, api } from "../services/api";
import { notifySaveError, notifySaved, notifySaving } from "../services/persistence";
import type { BatchQuoteItem, PriceAlertItem, Stock, WatchlistGroup } from "../types";
import { DataFreshness, ErrorState, LoadingState, PageHeading, Panel, StockTable, formatNumber } from "../components/ui";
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
  const [starredOnly, setStarredOnly] = useState(false);
  const [favoriteSectors, setFavoriteSectors] = useState<string[]>([]);
  const [groups, setGroups] = useState<WatchlistGroup[]>([]);
  const [selectedGroupId, setSelectedGroupId] = useState<number | null>(null);
  const [newGroupName, setNewGroupName] = useState("");
  const [alerts, setAlerts] = useState<PriceAlertItem[]>([]);
  const [alertSymbol, setAlertSymbol] = useState("");
  const [alertCondition, setAlertCondition] = useState<"above" | "below">("above");
  const [alertPrice, setAlertPrice] = useState("");
  const [alertNote, setAlertNote] = useState("");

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
      const [data, grpRes, alertRes, favRes] = await Promise.all([
        api.watchlist(),
        api.watchlistGroups().catch(() => ({ items: [] as WatchlistGroup[] })),
        api.alerts().catch(() => ({ items: [] as PriceAlertItem[] })),
        api.favorites().catch(() => ({ favorite_sectors: [] as string[], favorite_stocks: [] as string[] })),
      ]);
      if (loadSeqRef.current !== seq) return;
      const favSet = new Set((favRes.favorite_stocks ?? []).map((s) => s.toUpperCase()));
      setStocks((prev) => {
        const unsaved = prev.filter((item) => item.unsaved);
        const loaded = (data.items ?? []).map((item) => ({
          ...item,
          is_favorite: Boolean(item.is_favorite) || favSet.has(item.symbol.toUpperCase()),
        }));
        const loadedSet = new Set(loaded.map((s) => s.symbol.toUpperCase()));
        return [...loaded, ...unsaved.filter((u) => !loadedSet.has(u.symbol.toUpperCase()))];
      });
      setGroups(grpRes.items ?? []);
      setAlerts(alertRes.items ?? []);
      setFavoriteSectors(favRes.favorite_sectors ?? []);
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
  const sectors = useMemo(() => {
    const base = Array.from(new Set(stocks.map((stock) => stock.sector))).sort();
    const favSet = new Set(favoriteSectors);
    return [...favoriteSectors.filter((s) => base.includes(s)), ...base.filter((s) => !favSet.has(s))];
  }, [stocks, favoriteSectors]);

  const activeGroup = useMemo(
    () => groups.find((g) => g.id === selectedGroupId) ?? null,
    [groups, selectedGroupId],
  );

  const visibleStocks = useMemo(() => {
    const groupSyms = activeGroup ? new Set(activeGroup.symbols.map((s) => s.toUpperCase())) : null;
    const filtered = stocks.filter((stock) => {
      if (sector !== "All Sectors" && stock.sector !== sector) return false;
      if (starredOnly && !stock.is_favorite) return false;
      if (groupSyms && !groupSyms.has(stock.symbol.toUpperCase())) return false;
      return true;
    });
    return [...filtered].sort((a, b) => Number(Boolean(b.is_favorite)) - Number(Boolean(a.is_favorite)));
  }, [stocks, sector, starredOnly, activeGroup]);

  async function toggleStockStar(sym: string, current: boolean) {
    const upper = sym.toUpperCase();
    const next = !current;
    setStocks((prev) => prev.map((s) => (s.symbol.toUpperCase() === upper ? { ...s, is_favorite: next } : s)));
    notifySaving("Saving...");
    try {
      await api.toggleWatchlistFavorite(upper, next);
      notifySaved("Saved");
    } catch {
      setStocks((prev) => prev.map((s) => (s.symbol.toUpperCase() === upper ? { ...s, is_favorite: current } : s)));
      notifySaveError("Save failed");
    }
  }

  async function toggleSectorStar(sec: string) {
    if (!sec || sec === "All Sectors") return;
    const isFav = favoriteSectors.includes(sec);
    notifySaving("Saving...");
    try {
      const res = await api.toggleFavoriteSector(sec, !isFav);
      setFavoriteSectors(res.favorite_sectors ?? []);
      notifySaved("Saved");
    } catch {
      notifySaveError("Save failed");
    }
  }

  async function handleCreateGroup() {
    const name = newGroupName.trim();
    if (!name) return;
    notifySaving("Saving...");
    try {
      const res = await api.createWatchlistGroup(name, []);
      setGroups((prev) => [...prev, res.item]);
      setSelectedGroupId(res.item.id);
      setNewGroupName("");
      notifySaved("Saved");
      setMessage(res.message);
    } catch (err) {
      notifySaveError("Save failed");
      setError(err instanceof Error ? err.message : "Could not create group.");
    }
  }

  async function handleDeleteGroup(groupId: number) {
    notifySaving("Saving...");
    try {
      await api.deleteWatchlistGroup(groupId);
      setGroups((prev) => prev.filter((g) => g.id !== groupId));
      if (selectedGroupId === groupId) setSelectedGroupId(null);
      notifySaved("Saved");
    } catch (err) {
      notifySaveError("Save failed");
      setError(err instanceof Error ? err.message : "Could not delete group.");
    }
  }

  async function handleToggleStockInGroup(group: WatchlistGroup, sym: string) {
    const upper = sym.toUpperCase();
    const inGroup = group.symbols.some((s) => s.toUpperCase() === upper);
    notifySaving("Saving...");
    try {
      const res = inGroup
        ? await api.removeStockFromWatchlistGroup(group.id, upper)
        : await api.addStockToWatchlistGroup(group.id, upper);
      setGroups((prev) => prev.map((g) => (g.id === group.id ? res.item : g)));
      notifySaved("Saved");
    } catch {
      notifySaveError("Save failed");
    }
  }

  async function handleCreateAlert() {
    const sym = (alertSymbol || stocks[0]?.symbol || "").trim().toUpperCase();
    const priceNum = Number(alertPrice);
    if (!sym || !Number.isFinite(priceNum) || priceNum <= 0) return;
    notifySaving("Saving...");
    try {
      const res = await api.createAlert({
        symbol: sym,
        condition: alertCondition,
        target_price: priceNum,
        note: alertNote.trim() || undefined,
      });
      setAlerts((prev) => [res.item, ...prev]);
      setAlertPrice("");
      setAlertNote("");
      notifySaved("Saved");
      setMessage(res.message);
    } catch (err) {
      notifySaveError("Save failed");
      setError(err instanceof Error ? err.message : "Could not create alert.");
    }
  }

  async function handleDeleteAlert(alertId: number) {
    notifySaving("Saving...");
    try {
      await api.deleteAlert(alertId);
      setAlerts((prev) => prev.filter((a) => a.id !== alertId));
      notifySaved("Saved");
    } catch {
      notifySaveError("Save failed");
    }
  }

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
      <div className="notice-banner"><span className="notice-dot" /><span>Watchlist symbols are saved in the database per user and quotes are refreshed in one batched request{!schedule.marketIsOpen ? " (market closed · showing latest session close)." : "."}</span></div>
      {unavailableSymbols.length > 0 && <div className="notice-banner stale"><span className="notice-dot" /><span>Quotes unavailable for: {unavailableSymbols.join(", ")}</span></div>}
      {message && <div className="success-message">{message}</div>}
      {(error || refreshError) && <ErrorState message={refreshError || (stocks.length ? `Showing previous watchlist. ${error}` : error)} retry={error ? load : refreshQuotes} />}
      <Panel
        title={`${visibleStocks.length} of ${stocks.length} stocks · Last updated: ${lastUpdated ? formatTimeHHMM(lastUpdated) : "--:--"} PKT`}
        className="watchlist-panel"
        action={
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <button
              type="button"
              className={`sr-tab-btn ${starredOnly ? "active" : ""}`}
              onClick={() => setStarredOnly((v) => !v)}
              title="Show starred stocks only"
            >
              <Star size={13} fill={starredOnly ? "#eab308" : "none"} color="#eab308" /> Starred
            </button>
            <select aria-label="Filter watchlist by sector" value={sector} onChange={(event) => setSector(event.target.value)}>
              <option>All Sectors</option>
              {sectors.map((item) => (
                <option key={item} value={item}>
                  {favoriteSectors.includes(item) ? `★ ${item}` : item}
                </option>
              ))}
            </select>
            {sector !== "All Sectors" && (
              <button
                type="button"
                className="icon-button"
                onClick={() => void toggleSectorStar(sector)}
                title={favoriteSectors.includes(sector) ? `Unstar ${sector}` : `Star ${sector}`}
              >
                <Star size={14} fill={favoriteSectors.includes(sector) ? "#eab308" : "none"} color="#eab308" />
              </button>
            )}
          </div>
        }
      >
        <div className="wl-groups-toolbar">
          <button
            type="button"
            className={`sr-tab-btn ${selectedGroupId === null ? "active" : ""}`}
            onClick={() => setSelectedGroupId(null)}
          >
            All ({stocks.length})
          </button>
          {groups.map((grp) => (
            <div key={grp.id} className="wl-group-chip-wrap">
              <button
                type="button"
                className={`sr-tab-btn ${selectedGroupId === grp.id ? "active" : ""}`}
                onClick={() => setSelectedGroupId(selectedGroupId === grp.id ? null : grp.id)}
              >
                {grp.name} ({grp.symbols.length})
              </button>
              <button
                type="button"
                className="wl-group-del-btn"
                title={`Delete ${grp.name}`}
                onClick={() => void handleDeleteGroup(grp.id)}
              >
                ×
              </button>
            </div>
          ))}
          <div className="wl-group-add-inline">
            <input
              type="text"
              placeholder="New group name..."
              value={newGroupName}
              onChange={(e) => setNewGroupName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  void handleCreateGroup();
                }
              }}
            />
            <button type="button" className="button" onClick={() => void handleCreateGroup()}>
              <FolderPlus size={14} /> Add Group
            </button>
          </div>
        </div>

        {loading ? <LoadingState label="Loading saved watchlist…" /> :
          <StockTable
            stocks={visibleStocks}
            action={(stock) => (
              <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <button
                  type="button"
                  className="icon-button"
                  title={stock.is_favorite ? `Unstar ${stock.symbol}` : `Star ${stock.symbol}`}
                  aria-label={`Star ${stock.symbol}`}
                  onClick={() => void toggleStockStar(stock.symbol, Boolean(stock.is_favorite))}
                >
                  <Star size={14} fill={stock.is_favorite ? "#eab308" : "none"} color={stock.is_favorite ? "#eab308" : "currentColor"} />
                </button>
                {groups.length > 0 && (
                  <select
                    aria-label={`Assign ${stock.symbol} to group`}
                    value=""
                    onChange={(e) => {
                      const gid = Number(e.target.value);
                      const grp = groups.find((g) => g.id === gid);
                      if (grp) void handleToggleStockInGroup(grp, stock.symbol);
                    }}
                    className="wl-assign-select"
                  >
                    <option value="">+ Group</option>
                    {groups.map((grp) => {
                      const inGrp = grp.symbols.some((s) => s.toUpperCase() === stock.symbol.toUpperCase());
                      return (
                        <option key={grp.id} value={grp.id}>
                          {inGrp ? `✓ ${grp.name}` : grp.name}
                        </option>
                      );
                    })}
                  </select>
                )}
                <button className="icon-button danger-action" title={`Remove ${stock.symbol}`} aria-label={`Remove ${stock.symbol}`} onClick={() => remove(stock.symbol)}>
                  <Trash2 size={15} />
                </button>
              </div>
            )}
          />
        }
      </Panel>

      <Panel title={`Price Alerts (${alerts.length})`}>
        <div className="wl-alerts-form">
          <input
            type="text"
            placeholder="Symbol (e.g. OGDC)"
            value={alertSymbol}
            onChange={(e) => setAlertSymbol(e.target.value.toUpperCase())}
          />
          <select value={alertCondition} onChange={(e) => setAlertCondition(e.target.value as "above" | "below")}>
            <option value="above">Price Above</option>
            <option value="below">Price Below</option>
          </select>
          <input
            type="number"
            min="0.01"
            step="0.01"
            placeholder="Target PKR"
            value={alertPrice}
            onChange={(e) => setAlertPrice(e.target.value)}
          />
          <input
            type="text"
            placeholder="Optional note..."
            value={alertNote}
            onChange={(e) => setAlertNote(e.target.value)}
          />
          <button type="button" className="button" onClick={() => void handleCreateAlert()}>
            <Bell size={14} /> Add Alert
          </button>
        </div>
        {alerts.length === 0 ? (
          <p className="helper-text" style={{ marginTop: 8 }}>No price alerts saved yet.</p>
        ) : (
          <div className="wl-alerts-list">
            {alerts.map((al) => (
              <div key={al.id} className="wl-alert-item">
                <span>
                  <b>{al.symbol}</b> {al.condition === "above" ? "above" : "below"} <b>Rs. {formatNumber(al.target_price)}</b>
                  {al.note ? <small> — {al.note}</small> : null}
                </span>
                <button type="button" className="icon-button danger-action" onClick={() => void handleDeleteAlert(al.id)} title="Delete alert">
                  <Trash2 size={14} />
                </button>
              </div>
            ))}
          </div>
        )}
      </Panel>
    </>
  );
}
