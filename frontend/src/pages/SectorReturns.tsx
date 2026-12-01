import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Crown } from "lucide-react";
import { PageHeading, Panel } from "../components/ui";
import { api } from "../services/api";
import type {
  SectorKingBlock,
  SectorReturnColumn,
  SectorReturnGrid,
  SectorReturnTile,
  SectorReturnsResponse,
} from "../types";

type SectorReturnsTab = "yearly" | "half-yearly" | "quarterly" | "kings";

interface SelectedTileState {
  gridKey: string;
  colLabel: string;
  tile: SectorReturnTile;
}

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

function RankingGrid({
  gridKey,
  grid,
  selected,
  onSelectTile,
}: {
  gridKey: string;
  grid: SectorReturnGrid;
  selected: SelectedTileState | null;
  onSelectTile: (next: SelectedTileState | null) => void;
}) {
  return (
    <div className="sr-grid-scroll">
      <div className="sr-columns-track">
        {grid.columns.map((col: SectorReturnColumn) => (
          <div key={col.id} className="sr-col">
            <div className="sr-period-header">{col.label}</div>
            <div className={`sr-kse-box ${col.kse100_return_pct === null ? "is-na" : ""}`}>
              <span className="sr-kse-label">KSE-100</span>
              <span className="sr-kse-val">{formatReturnPct(col.kse100_return_pct)}</span>
            </div>
            {col.sectors.map((tile: SectorReturnTile) => {
              const isSelected =
                selected?.gridKey === gridKey &&
                selected.colLabel === col.label &&
                selected.tile.sector === tile.sector;
              const isNa = tile.return_pct === null;
              return (
                <button
                  key={`${col.id}-${tile.sector}`}
                  type="button"
                  className={`sr-sector-tile ${isNa ? "is-na" : ""} ${isSelected ? "is-selected" : ""}`}
                  style={isNa ? undefined : { backgroundColor: tile.color, color: tile.text_color }}
                  title={`${tile.sector} (${col.label}): ${formatReturnPct(tile.return_pct, 1)} — Click for stocks`}
                  onClick={() =>
                    onSelectTile(isSelected ? null : { gridKey, colLabel: col.label, tile })
                  }
                >
                  <span className="sr-tile-name">{tile.sector}</span>
                  <span className="sr-tile-val">{formatReturnPct(tile.return_pct)}</span>
                </button>
              );
            })}
          </div>
        ))}
      </div>
    </div>
  );
}

function StockBreakdownDrawer({
  selected,
  onClose,
}: {
  selected: SelectedTileState;
  onClose: () => void;
}) {
  const { tile, colLabel } = selected;
  return (
    <div className="sr-breakdown-card" role="region" aria-label={`${tile.sector} ${colLabel} constituent returns`}>
      <div className="sr-breakdown-head">
        <div className="sr-breakdown-title">
          <span
            className="sr-breakdown-pill"
            style={{ backgroundColor: tile.color, color: tile.text_color }}
          >
            {tile.sector}
          </span>
          <strong>
            {colLabel} Median: {formatReturnPct(tile.return_pct, 1)}
          </strong>
          <span className="sr-panel-meta">
            ({tile.valid_count}/{tile.total_count} stocks with period data)
          </span>
        </div>
        <button type="button" className="sr-breakdown-close" onClick={onClose}>
          Close
        </button>
      </div>
      <div className="sr-breakdown-stocks">
        {tile.stocks.map((st) => {
          const isNa = st.return_pct === null;
          const cls = isNa ? "sr-na-text" : (st.return_pct ?? 0) >= 0 ? "sr-pos" : "sr-neg";
          return (
            <div key={st.symbol} className="sr-breakdown-stock-tile">
              <Link to={`/chart?symbol=${encodeURIComponent(st.symbol)}`}>{st.symbol}</Link>
              <span className={cls}>{formatReturnPct(st.return_pct, 1)}</span>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function SectorKingsSection({ blocks }: { blocks: SectorKingBlock[] }) {
  return (
    <div className="sr-kings-list">
      {blocks.map((block) => (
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
              <h3>{block.sector}</h3>
            </div>
            <span className="sr-panel-meta">{block.stocks.length} listed stocks</span>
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
                  <td className="sr-king-row-label">Sector median</td>
                  {block.median_returns.map((val, idx) => (
                    <td
                      key={`${block.sector}-med-${block.periods[idx]}`}
                      className="sr-king-cell"
                      style={heatCellStyle(val)}
                    >
                      {formatReturnPct(val)}
                    </td>
                  ))}
                </tr>
                {block.stocks.map((st) => (
                  <tr key={st.symbol}>
                    <td className="sr-king-row-label">{st.symbol}</td>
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
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ))}
    </div>
  );
}

export function SectorReturns() {
  const [activeTab, setActiveTab] = useState<SectorReturnsTab>("yearly");
  const [data, setData] = useState<SectorReturnsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<SelectedTileState | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .sectorReturns()
      .then((res) => {
        if (!active) return;
        setData(res);
        setError(null);
      })
      .catch((err) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Unable to load sector returns data.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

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

  return (
    <div className="page-stack sr-page">
      <PageHeading
        title="PSX Sector Returns"
        description="Price return ranked best to worst per period, calculated from stored daily closes (click any tile to inspect stocks)"
        action={
          <div className="sr-status-chip">
            <span className="sr-status-dot" />
            <span>
              {data ? `${data.stock_count}/${data.total_configured} Stocks • As of ${data.as_of}` : "Loading history..."}
            </span>
          </div>
        }
      />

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
          action={<span className="sr-panel-meta">KSE-100 on top • Fixed sector colours • Swipe right on mobile</span>}
        >
          <RankingGrid
            gridKey={activeTab}
            grid={currentGrid}
            selected={selected}
            onSelectTile={setSelected}
          />

          {selected && <div style={{ marginTop: 14 }}><StockBreakdownDrawer selected={selected} onClose={() => setSelected(null)} /></div>}

          <div className="sr-legend-grid">
            {data.legend.map((item) => (
              <div key={item.sector} className="sr-legend-item">
                <span className="sr-legend-swatch" style={{ backgroundColor: item.color }} />
                <span>
                  <strong>{item.sector}:</strong> {item.stocks.join(" ")}
                </span>
              </div>
            ))}
          </div>
        </Panel>
      )}

      {!loading && data && activeTab === "kings" && (
        <Panel
          title="Sector Kings"
          action={<span className="sr-panel-meta">Year-by-year Sector Median + constituent stock returns</span>}
        >
          <SectorKingsSection blocks={data.sector_kings} />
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
            <strong>Coverage notes:</strong> Daily stock history starts {data.first_date ?? "N/A"}. Missing stocks:{" "}
            {data.missing_stocks.length > 0 ? data.missing_stocks.join(", ") : "None (68/68 loaded)"}.{" "}
            {data.partial_stocks.length > 0 &&
              `Partial date spans: ${data.partial_stocks
                .map((p) => `${p.symbol} (${p.first_date} to ${p.last_date})`)
                .join(", ")}. `}
            KSE-100 annual closes start {data.kse100_first_date ?? "N/A"} and daily KSE-100 starts{" "}
            {data.kse100_daily_first ?? "N/A"}; Half-Yearly and Quarterly KSE-100 cells without historical close data display N/A.
          </div>
          <div className="sr-footer-row">
            <span>median of listed stocks, price return only</span>
            <span>Data as of {data.as_of}</span>
          </div>
        </div>
      )}
    </div>
  );
}
