import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Crown } from "lucide-react";
import { formatMarketTimestamp, PageHeading, Panel } from "../components/ui";
import { usePolling } from "../hooks/usePolling";
import { readCachedJson, saveWithRetry, scopedCacheKey, writeCachedJson } from "../services/persistence";
import { api } from "../services/api";
import type {
  SectorKingBlock,
  SectorReturnColumn,
  SectorReturnGrid,
  SectorReturnTile,
  SectorReturnsResponse,
} from "../types";

type SectorReturnsTab = "yearly" | "half-yearly" | "quarterly" | "kings";
type TopNOption = "3" | "5" | "all";

interface SelectedTileState {
  gridKey: string;
  colLabel: string;
  sector: string;
}

const KINGS_ONLY_STORAGE_KEY = "sector-returns-kings-only";
const TOP_N_STORAGE_PREFIX = "psa_sector_returns_top_n_v2";

function formatReturnPct(value: number | null, decimals = 0): string {
  if (value === null || Number.isNaN(value)) return "N/A";
  const abs = decimals === 0 ? `${Math.round(Math.abs(value))}` : Math.abs(value).toFixed(decimals);
  if (value > 0) return `+${abs}%`;
  if (value < 0) return `-${abs}%`;
  return decimals === 0 ? "+0%" : "+0.0%";
}

function heatCellStyle(value: number | null): { backgroundColor: string; color: string } {
  if (value === null || Number.isNaN(value)) {
    return { backgroundColor: "#334155", color: "#cbd5e1" };
  }
  if (value >= 60) return { backgroundColor: "#14532d", color: "#ecfdf5" };
  if (value >= 25) return { backgroundColor: "#166534", color: "#f0fdf4" };
  if (value >= 0) return { backgroundColor: "#15803d44", color: "#86efac" };
  if (value > -20) return { backgroundColor: "#991b1b44", color: "#fca5a5" };
  return { backgroundColor: "#7f1d1d", color: "#fee2e2" };
}

function sortColumnTiles(tiles: SectorReturnTile[], kingsOnly: boolean): SectorReturnTile[] {
  return [...tiles].sort((a, b) => {
    const va = kingsOnly ? a.kings_return_pct : a.all_return_pct;
    const vb = kingsOnly ? b.kings_return_pct : b.all_return_pct;
    if (va === null && vb === null) return a.sector.localeCompare(b.sector);
    if (va === null) return 1;
    if (vb === null) return -1;
    if (vb !== va) return vb - va;
    return a.sector.localeCompare(b.sector);
  });
}

function RankingGrid({
  gridKey,
  grid,
  selected,
  onSelectTile,
  kingsOnly,
  topN,
}: {
  gridKey: string;
  grid: SectorReturnGrid;
  selected: SelectedTileState | null;
  onSelectTile: (next: SelectedTileState | null) => void;
  kingsOnly: boolean;
  topN: TopNOption;
}) {
  return (
    <div className="sr-grid-scroll">
      <div className="sr-columns-track">
        {grid.columns.map((col: SectorReturnColumn) => {
          const allSorted = sortColumnTiles(col.sectors, kingsOnly);
          const sortedTiles = topN === "all" ? allSorted : allSorted.slice(0, Number(topN));
          return (
            <div key={col.id} className="sr-col">
              <div className="sr-period-header">{col.label}</div>
              <div className={`sr-kse-box ${col.kse100_return_pct === null ? "is-na" : ""}`}>
                <span className="sr-kse-label">KSE-100</span>
                <span className="sr-kse-val">{formatReturnPct(col.kse100_return_pct)}</span>
              </div>
              {sortedTiles.map((tile: SectorReturnTile) => {
                const isSelected =
                  selected?.gridKey === gridKey &&
                  selected.colLabel === col.label &&
                  selected.sector === tile.sector;
                const shownReturn = kingsOnly ? tile.kings_return_pct : tile.all_return_pct;
                const shownIsNa = shownReturn === null;
                return (
                  <button
                    key={`${col.id}-${tile.sector}`}
                    type="button"
                    className={`sr-sector-tile ${shownIsNa ? "is-na" : ""} ${isSelected ? "is-selected" : ""}`}
                    style={shownIsNa ? undefined : { backgroundColor: tile.color, color: tile.text_color }}
                    title={`${tile.sector} (${col.label}, ${kingsOnly ? "Kings only" : "All stocks"}): ${formatReturnPct(shownReturn, 1)} — Click for stocks`}
                    onClick={() =>
                      onSelectTile(isSelected ? null : { gridKey, colLabel: col.label, sector: tile.sector })
                    }
                  >
                    <span className="sr-tile-name">{tile.sector}</span>
                    <span className="sr-tile-val">{formatReturnPct(shownReturn)}</span>
                  </button>
                );
              })}
            </div>
          );
        })}
      </div>
    </div>
  );
}

function StockBreakdownDrawer({
  grid,
  selected,
  onClose,
  kingsOnly,
}: {
  grid: SectorReturnGrid;
  selected: SelectedTileState;
  onClose: () => void;
  kingsOnly: boolean;
}) {
  const col = grid.columns.find((c) => c.label === selected.colLabel);
  const tile = col?.sectors.find((s) => s.sector === selected.sector);
  if (!tile) return null;

  const kings = tile.stocks.filter((st) => st.is_king);
  const others = tile.stocks.filter((st) => !st.is_king);
  const medianVal = kingsOnly ? tile.kings_return_pct : tile.all_return_pct;
  const activeCount = kingsOnly ? tile.valid_count : (tile.all_valid_count ?? tile.stocks.filter((s) => s.return_pct !== null).length);
  const totalCount = kingsOnly ? (tile.total_kings ?? kings.length) : tile.total_count;

  const renderStockTile = (st: typeof tile.stocks[number], isKing: boolean) => {
    const isNa = st.return_pct === null;
    const cls = isNa ? "sr-na-text" : (st.return_pct ?? 0) >= 0 ? "sr-pos" : "sr-neg";
    return (
      <div key={st.symbol} className={`sr-breakdown-stock-tile ${isKing ? "" : "sr-other-row"}`}>
        <div>
          {isKing && <span className="sr-star" aria-label="King stock">★</span>}
          <Link to={`/chart?symbol=${encodeURIComponent(st.symbol)}`}>{st.symbol}</Link>
          {st.size_label && <span className="sr-size-tag">{st.size_label}</span>}
        </div>
        <span className={cls}>{formatReturnPct(st.return_pct, 1)}</span>
      </div>
    );
  };

  return (
    <div className="sr-breakdown-card" role="region" aria-label={`${tile.sector} ${selected.colLabel} constituent returns`}>
      <div className="sr-breakdown-head">
        <div className="sr-breakdown-title">
          <span
            className="sr-breakdown-pill"
            style={{ backgroundColor: tile.color, color: tile.text_color }}
          >
            {tile.sector}: {kings.length} kings + {others.length} others
          </span>
          <strong>
            {selected.colLabel} Median ({kingsOnly ? "Kings only" : "All stocks"}): {formatReturnPct(medianVal, 1)}
          </strong>
          <span className="sr-panel-meta">
            ({activeCount}/{totalCount} {kingsOnly ? "kings" : "stocks"} with period data)
          </span>
        </div>
        <button type="button" className="sr-breakdown-close" onClick={onClose}>
          Close
        </button>
      </div>

      <div className="sr-breakdown-stocks">
        {kings.map((st) => renderStockTile(st, true))}
      </div>

      {others.length > 0 && (
        <>
          <div className="sr-breakdown-divider" aria-hidden="true" />
          <div className="sr-breakdown-stocks">
            {others.map((st) => renderStockTile(st, false))}
          </div>
        </>
      )}
    </div>
  );
}

function SectorKingsSection({ blocks, kingsOnly }: { blocks: SectorKingBlock[]; kingsOnly: boolean }) {
  return (
    <div className="sr-kings-list">
      {blocks.map((block) => {
        const medianRow = kingsOnly ? block.median_returns : (block.all_median_returns ?? block.median_returns);
        const basisText =
          block.method === "market_cap"
            ? "market cap"
            : block.method === "traded_value"
              ? "traded value"
              : block.method === "mixed"
                ? "market cap / traded value"
                : "";
        return (
          <div key={block.sector} className="sr-king-block">
            <div className="sr-king-head">
              <div className="sr-king-title">
                <span
                  className="sr-legend-swatch"
                  style={{ backgroundColor: block.color }}
                />
                <span className="sr-king-icon">
                  <Crown size={14} />
                </span>
                <h3>
                  {block.sector}: {block.kings.length} kings + {block.others.length} others
                </h3>
              </div>
              <span className="sr-panel-meta">
                {basisText ? `Size basis: ${basisText}` : `${block.stocks.length} listed stocks`}
                {block.excluded.length > 0 ? ` • ${block.excluded.length} excluded` : ""}
              </span>
            </div>
            <div className="sr-king-table-scroll">
              <table className="sr-king-table">
                <thead>
                  <tr>
                    <th>Stock</th>
                    {block.periods.map((p) => (
                      <th key={p}>{p}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  <tr className="sr-king-row-median">
                    <td className="sr-king-row-label">
                      Sector median <small>({kingsOnly ? "Kings" : "All"})</small>
                    </td>
                    {medianRow.map((val, idx) => (
                      <td
                        key={`${block.sector}-med-${block.periods[idx]}`}
                        className="sr-king-cell"
                        style={heatCellStyle(val)}
                      >
                        {formatReturnPct(val)}
                      </td>
                    ))}
                  </tr>
                  {block.kings.map((symbol) => {
                    const st = block.stocks.find((row) => row.symbol === symbol);
                    if (!st) return null;
                    const basis = block.size_basis[symbol];
                    return (
                      <tr key={st.symbol} className="sr-king-row">
                        <td className="sr-king-row-label">
                          <span className="sr-star" role="img" aria-label="King stock">★</span>
                          <strong>{st.symbol}</strong>
                          {basis ? <span className="sr-size-tag">{basis.label}</span> : null}
                        </td>
                        {st.returns.map((val, idx) => (
                          <td
                            key={`${st.symbol}-${block.periods[idx]}`}
                            className="sr-king-cell"
                            style={heatCellStyle(val)}
                          >
                            {formatReturnPct(val)}
                          </td>
                        ))}
                      </tr>
                    );
                  })}
                  {block.others.length > 0 && (
                    <tr className="sr-others-divider"><td colSpan={block.periods.length + 1} /></tr>
                  )}
                  {block.others.map((symbol) => {
                    const st = block.stocks.find((row) => row.symbol === symbol);
                    if (!st) return null;
                    const basis = block.size_basis[symbol];
                    return (
                      <tr key={st.symbol} className="sr-other-row">
                        <td className="sr-king-row-label">
                          {st.symbol}
                          {basis ? <span className="sr-size-tag">{basis.label}</span> : null}
                        </td>
                        {st.returns.map((val, idx) => (
                          <td key={`${st.symbol}-${block.periods[idx]}`} className="sr-king-cell" style={heatCellStyle(val)}>
                            {formatReturnPct(val)}
                          </td>
                        ))}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function SectorReturns() {
  const [activeTab, setActiveTab] = useState<SectorReturnsTab>("yearly");
  const [data, setData] = useState<SectorReturnsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<SelectedTileState | null>(null);
  const [kingsOnly, setKingsOnly] = useState(() => {
    const saved = localStorage.getItem(KINGS_ONLY_STORAGE_KEY);
    return saved === null ? true : saved === "true";
  });
  const [topN, setTopN] = useState<TopNOption>(() => {
    const cached = readCachedJson<{ topN?: TopNOption }>(scopedCacheKey(TOP_N_STORAGE_PREFIX), {});
    return cached.topN === "3" || cached.topN === "5" || cached.topN === "all" ? cached.topN : "all";
  });
  const userToggledRef = useRef(false);
  const hasLoadedRef = useRef(false);

  const handleSetKingsOnly = (nextValue: boolean) => {
    userToggledRef.current = true;
    const prevValue = kingsOnly;
    setKingsOnly(nextValue);
    void saveWithRetry(
      "sector returns kingsOnly",
      () => api.saveSectorReturnsSettings({ kingsOnly: nextValue, updatedAt: Date.now() }),
      {
        onSaved: (res) => {
          const saved = res?.settings;
          const confirmed = typeof saved?.kingsOnly === "boolean" ? saved.kingsOnly : nextValue;
          setKingsOnly(confirmed);
          try {
            localStorage.setItem(KINGS_ONLY_STORAGE_KEY, String(confirmed));
            writeCachedJson(scopedCacheKey(TOP_N_STORAGE_PREFIX), {
              kingsOnly: confirmed,
              topN: saved?.topN ?? topN,
            });
          } catch {
            // Ignore storage quota errors
          }
        },
      },
    ).catch(() => {
      setKingsOnly(prevValue);
    });
  };

  const handleSetTopN = (nextTopN: TopNOption) => {
    userToggledRef.current = true;
    const prevTopN = topN;
    setTopN(nextTopN);
    void saveWithRetry(
      "sector returns topN",
      () => api.saveSectorReturnsSettings({ topN: nextTopN, updatedAt: Date.now() }),
      {
        onSaved: (res) => {
          const saved = res?.settings;
          const confirmed =
            saved?.topN === "3" || saved?.topN === "5" || saved?.topN === "all" ? saved.topN : nextTopN;
          setTopN(confirmed);
          try {
            writeCachedJson(scopedCacheKey(TOP_N_STORAGE_PREFIX), {
              kingsOnly: typeof saved?.kingsOnly === "boolean" ? saved.kingsOnly : kingsOnly,
              topN: confirmed,
            });
          } catch {
            // Ignore storage quota errors
          }
        },
      },
    ).catch(() => {
      setTopN(prevTopN);
    });
  };

  useEffect(() => {
    let active = true;
    api
      .sectorReturnsSettings()
      .then((res) => {
        if (!active || userToggledRef.current) return;
        const s = res?.settings;
        if (s && typeof s.kingsOnly === "boolean") {
          setKingsOnly(s.kingsOnly);
          localStorage.setItem(KINGS_ONLY_STORAGE_KEY, String(s.kingsOnly));
        }
        if (s && (s.topN === "3" || s.topN === "5" || s.topN === "all")) {
          setTopN(s.topN);
          writeCachedJson(scopedCacheKey(TOP_N_STORAGE_PREFIX), { kingsOnly: s.kingsOnly, topN: s.topN });
        }
      })
      .catch(() => {
        // Fallback to localStorage cache cleanly when offline
      });
    return () => {
      active = false;
    };
  }, []);

  const loadSectorReturns = useCallback(async () => {
    if (!hasLoadedRef.current) {
      setLoading(true);
    }
    try {
      const res = await api.sectorReturns();
      hasLoadedRef.current = true;
      setData(res);
      setError(null);
    } catch (err) {
      if (!hasLoadedRef.current) {
        setError(err instanceof Error ? err.message : "Unable to load sector returns data.");
      }
    } finally {
      setLoading(false);
    }
  }, []);

  usePolling(loadSectorReturns, true);

  const currentGrid: SectorReturnGrid | null = data
    ? activeTab === "yearly"
      ? data.yearly
      : activeTab === "half-yearly"
        ? data.half_yearly
        : activeTab === "quarterly"
          ? data.quarterly
          : null
    : null;

  const gridTitle =
    activeTab === "yearly"
      ? `Yearly Sector Returns (${data?.yearly.periods[0] ?? "2017"} – ${data?.yearly.periods[data.yearly.periods.length - 1] ?? "YTD"})`
      : activeTab === "half-yearly"
        ? "Half-Yearly Sector Returns (H1 / H2)"
        : "Quarterly Sector Returns (Last 8 Quarters)";

  const basisFootnote = data?.method_summary ?? "market cap";
  const calcDate = data?.calculated_at ?? data?.as_of ?? "";
  const asOfPktText = data?.as_of_timestamp
    ? `As of ${formatMarketTimestamp(data.as_of_timestamp)} PKT`
    : data?.as_of
      ? `As of ${data.as_of} PKT`
      : "Loading history...";

  return (
    <div className="page-stack sr-page">
      <PageHeading
        title="PSX Sector Returns"
        description="Price return ranked best to worst per period, calculated from stored daily closes and live quotes while open (click any tile to inspect stocks)"
        action={
          <div className="sr-status-chip">
            <span className="sr-status-dot" />
            <span>
              {data ? `${data.stock_count}/${data.total_configured} Stocks • ${asOfPktText}` : "Loading history..."}
            </span>
          </div>
        }
      />

      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: "10px" }}>
        <div className="sr-tabs-bar" role="tablist" aria-label="Sector Return Periods">
          {(
            [
              { id: "yearly", label: "Yearly" },
              { id: "half-yearly", label: "Half-Yearly" },
              { id: "quarterly", label: "Quarterly" },
              { id: "kings", label: "Sector Kings" },
            ] as Array<{ id: SectorReturnsTab; label: string }>
          ).map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.id}
              className={`sr-tab-btn ${activeTab === tab.id ? "active" : ""}`}
              onClick={() => {
                setActiveTab(tab.id);
                setSelected(null);
              }}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
          <div className="sr-kings-switch" role="group" aria-label="Show top ranked sectors">
            {(["3", "5", "all"] as TopNOption[]).map((opt) => (
              <button
                key={opt}
                type="button"
                aria-pressed={topN === opt}
                className={topN === opt ? "active" : ""}
                onClick={() => handleSetTopN(opt)}
              >
                {opt === "all" ? "All" : `Top ${opt}`}
              </button>
            ))}
          </div>

          <div className="sr-kings-switch" role="group" aria-label="Sector stock selection">
            <button
              type="button"
              aria-pressed={kingsOnly}
              className={kingsOnly ? "active" : ""}
              onClick={() => handleSetKingsOnly(true)}
            >
              Kings only
            </button>
            <button
              type="button"
              aria-pressed={!kingsOnly}
              className={!kingsOnly ? "active" : ""}
              onClick={() => handleSetKingsOnly(false)}
            >
              All stocks
            </button>
          </div>
        </div>
      </div>

      {loading && (
        <Panel title="Loading PSX Sector Returns">
          <div className="psa-skel-row">
            <span className="psa-skel-bar" style={{ width: "260px", height: "16px" }} />
            <span className="psa-skel-bar" style={{ width: "160px", height: "16px" }} />
          </div>
        </Panel>
      )}

      {!loading && error && (
        <Panel title="Sector Returns Unavailable">
          <p className="sr-neg">{error}</p>
        </Panel>
      )}

      {!loading && data && activeTab !== "kings" && currentGrid && (
        <Panel
          title={gridTitle}
          action={
            <span className="sr-panel-meta">
              {asOfPktText} • {kingsOnly ? "Median of ★ Kings" : "Median of All Listed Stocks"} • Fixed sector colours • Swipe right on mobile
            </span>
          }
        >
          <RankingGrid
            gridKey={activeTab}
            grid={currentGrid}
            selected={selected}
            onSelectTile={setSelected}
            kingsOnly={kingsOnly}
            topN={topN}
          />

          {selected && (
            <div style={{ marginTop: 14 }}>
              <StockBreakdownDrawer
                grid={currentGrid}
                selected={selected}
                onClose={() => setSelected(null)}
                kingsOnly={kingsOnly}
              />
            </div>
          )}

          <div className="sr-legend-grid">
            {data.legend.map((item) => {
              const starList = item.kings && item.kings.length > 0 ? item.kings : item.stocks;
              const othersCount = item.others ? item.others.length : Math.max(0, item.stocks.length - starList.length);
              return (
                <div key={item.sector} className="sr-legend-item">
                  <span className="sr-legend-swatch" style={{ backgroundColor: item.color }} />
                  <span>
                    <strong>{item.sector}:</strong> ★ {starList.join(" ")}
                    {othersCount > 0 ? ` (+${othersCount} others)` : ""}
                  </span>
                </div>
              );
            })}
          </div>
        </Panel>
      )}

      {!loading && data && activeTab === "kings" && (
        <Panel
          title="Sector Kings"
          action={
            <span className="sr-panel-meta">
              {asOfPktText} • Median uses {kingsOnly ? "★ Kings only" : "All listed stocks"} • Sorted largest → smallest
            </span>
          }
        >
          <SectorKingsSection blocks={data.sector_kings} kingsOnly={kingsOnly} />
        </Panel>
      )}

      {data && (
        <div className="sr-footnote-box">
          <div>
            <strong>Split adjustments (&ge; 38% 1-day drop):</strong>{" "}
            {data.split_events.length > 0
              ? data.split_events
                  .map(
                    (ev) =>
                      `${ev.symbol} on ${ev.date} (${ev.prev_close} → ${ev.close}, ${ev.drop_pct}%, factor ${ev.factor}x)`
                  )
                  .join(" • ")
              : "None detected in unadjusted series."}
            {data.pre_adjusted_splits.length > 0 && (
              <>
                {" "}
                | Corporate splits already back-adjusted in PSX Lens EOD history:{" "}
                {data.pre_adjusted_splits.map((s) => `${s.symbol} ${s.ratio} (${s.date})`).join(", ")}.
              </>
            )}
          </div>
          <div>
            <strong>Coverage notes:</strong> Daily stock history starts {data.first_date ?? "N/A"} ({data.stock_count}/{data.total_configured} active sector stocks loaded; missing:{" "}
            {data.missing_stocks.length > 0 ? data.missing_stocks.join(", ") : "None"}).{" "}
            {data.partial_stocks.length > 0 &&
              `${data.partial_stocks.length} stocks have shorter histories starting after 2016 (earlier periods show N/A). `}
            KSE-100 annual closes start {data.kse100_first_date ?? "N/A"} and daily KSE-100 starts{" "}
            {data.kse100_daily_first ?? "N/A"}; Half-Yearly and Quarterly KSE-100 cells without historical close data display N/A.
          </div>
          <div className="sr-footer-row">
            <span>
              Sector return = median of the starred stocks. Stars = largest stocks by {basisFootnote}, as of {calcDate}. Other stocks are shown for reference.
            </span>
            <span>Data as of {data.as_of}</span>
          </div>
        </div>
      )}
    </div>
  );
}
