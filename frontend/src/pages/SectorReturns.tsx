import { useState } from "react";
import { BarChart3, CalendarRange, Crown, Layers } from "lucide-react";
import { PageHeading, Panel } from "../components/ui";

type ReturnsTab = "all" | "yearly" | "half-yearly" | "quarterly" | "kings";

const TEMPLATE_SECTORS = [
  { sector: "Commercial Banks", kings: ["MEBL", "HBL", "UBL", "MCB", "BAHL"] },
  { sector: "Oil & Gas Exploration", kings: ["OGDC", "PPL", "MARI", "POL"] },
  { sector: "Fertilizer", kings: ["FFC", "EFERT", "FATIMA", "FFBL"] },
  { sector: "Cement", kings: ["LUCK", "FCCL", "DGKC", "CHCC", "PIOC"] },
  { sector: "Power Generation & Distribution", kings: ["HUBC", "NCPL", "NPL", "LPL"] },
  { sector: "Oil & Gas Marketing", kings: ["PSO", "SNGP", "SSGC", "APL"] },
  { sector: "Automobile Assembler", kings: ["MTL", "INDU", "HCAR", "SAZEW"] },
  { sector: "Technology & Communication", kings: ["SYS", "TRG", "AVN", "NETSOL"] },
  { sector: "Pharmaceuticals", kings: ["SEARL", "HALEON", "GLAXO", "FEROZ"] },
  { sector: "Chemicals", kings: ["EPCL", "COLG", "LCI", "LOTCHEM"] },
];

export function SectorReturns() {
  const [activeTab, setActiveTab] = useState<ReturnsTab>("all");

  const showYearly = activeTab === "all" || activeTab === "yearly";
  const showHalfYearly = activeTab === "all" || activeTab === "half-yearly";
  const showQuarterly = activeTab === "all" || activeTab === "quarterly";
  const showKings = activeTab === "all" || activeTab === "kings";

  return (
    <div className="sr-page">
      <PageHeading
        title="PSX Sector Returns"
        description="Yearly, Half-Yearly, Quarterly PSX sector performance and Sector Kings leaderboard."
        action={
          <div className="sr-status-chip">
            <span className="sr-status-dot" />
            Layout Ready · Data Pending
          </div>
        }
      />

      {/* Section Tabs */}
      <div className="sr-tabs-bar" role="tablist" aria-label="Sector returns views">
        {(
          [
            { id: "all", label: "Overview (All)" },
            { id: "yearly", label: "Yearly Returns" },
            { id: "half-yearly", label: "Half-Yearly Returns" },
            { id: "quarterly", label: "Quarterly Returns" },
            { id: "kings", label: "Sector Kings" },
          ] as const
        ).map((tab) => (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={activeTab === tab.id}
            className={`sr-tab-btn ${activeTab === tab.id ? "active" : ""}`}
            onClick={() => setActiveTab(tab.id)}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Yearly Sector Returns */}
      {showYearly && (
        <Panel
          title="Yearly Sector Returns (1Y)"
          action={
            <span className="sr-panel-meta">
              <CalendarRange size={14} /> Annual Comparison
            </span>
          }
        >
          <div className="sr-chart-placeholder">
            <BarChart3 size={28} className="muted" />
            <div>
              <strong>Yearly Sector Returns Chart</strong>
              <p>Chart container ready — yearly sector return bars will appear here once historical series data is connected.</p>
            </div>
          </div>

          <div className="table-wrap" style={{ marginTop: 14 }}>
            <table className="sr-table">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Sector</th>
                  <th>1Y Return %</th>
                  <th>YTD Return %</th>
                  <th>Median Stock %</th>
                  <th>Top Gainer</th>
                </tr>
              </thead>
              <tbody>
                {TEMPLATE_SECTORS.map((row, idx) => (
                  <tr key={row.sector}>
                    <td className="sr-num">{idx + 1}</td>
                    <td><strong>{row.sector}</strong></td>
                    <td className="sr-num muted">—</td>
                    <td className="sr-num muted">—</td>
                    <td className="sr-num muted">—</td>
                    <td className="muted">{row.kings[0]}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      )}

      {/* Half-Yearly & Quarterly Sector Returns */}
      {(showHalfYearly || showQuarterly) && (
        <div className={showHalfYearly && showQuarterly ? "two-column-grid" : ""}>
          {showHalfYearly && (
            <Panel
              title="Half-Yearly Sector Returns (6M)"
              action={
                <span className="sr-panel-meta">
                  <Layers size={14} /> H1 / 6-Month
                </span>
              }
            >
              <div className="sr-chart-placeholder sr-chart-placeholder-sm">
                <BarChart3 size={22} className="muted" />
                <div>
                  <strong>Half-Yearly Comparison Chart</strong>
                  <p>6-month sector ranking visualization placeholder.</p>
                </div>
              </div>
              <div className="table-wrap" style={{ marginTop: 12 }}>
                <table className="sr-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Sector</th>
                      <th>6M Return %</th>
                      <th>Median %</th>
                    </tr>
                  </thead>
                  <tbody>
                    {TEMPLATE_SECTORS.slice(0, 8).map((row, idx) => (
                      <tr key={row.sector}>
                        <td className="sr-num">{idx + 1}</td>
                        <td><strong>{row.sector}</strong></td>
                        <td className="sr-num muted">—</td>
                        <td className="sr-num muted">—</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
          )}

          {showQuarterly && (
            <Panel
              title="Quarterly Sector Returns (3M)"
              action={
                <span className="sr-panel-meta">
                  <Layers size={14} /> Q-o-Q / 3-Month
                </span>
              }
            >
              <div className="sr-chart-placeholder sr-chart-placeholder-sm">
                <BarChart3 size={22} className="muted" />
                <div>
                  <strong>Quarterly Comparison Chart</strong>
                  <p>3-month sector ranking visualization placeholder.</p>
                </div>
              </div>
              <div className="table-wrap" style={{ marginTop: 12 }}>
                <table className="sr-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Sector</th>
                      <th>3M Return %</th>
                      <th>Median %</th>
                    </tr>
                  </thead>
                  <tbody>
                    {TEMPLATE_SECTORS.slice(0, 8).map((row, idx) => (
                      <tr key={row.sector}>
                        <td className="sr-num">{idx + 1}</td>
                        <td><strong>{row.sector}</strong></td>
                        <td className="sr-num muted">—</td>
                        <td className="sr-num muted">—</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Panel>
          )}
        </div>
      )}

      {/* Sector Kings (Median Return + Major Stocks) */}
      {showKings && (
        <Panel
          title="Sector Kings"
          action={
            <span className="sr-panel-meta">
              <Crown size={14} /> Median Return + Major Stocks
            </span>
          }
        >
          <div className="sr-kings-grid">
            {TEMPLATE_SECTORS.map((item) => (
              <article className="sr-king-card" key={item.sector}>
                <div className="sr-king-head">
                  <div className="sr-king-title">
                    <span className="sr-king-icon">
                      <Crown size={14} />
                    </span>
                    <h3>{item.sector}</h3>
                  </div>
                  <div className="sr-king-median">
                    <small>Median Return</small>
                    <strong>—</strong>
                  </div>
                </div>

                <div className="sr-king-stocks">
                  {item.kings.map((sym) => (
                    <div className="sr-king-stock-row" key={sym}>
                      <span className="sr-king-sym">{sym}</span>
                      <span className="sr-king-ret muted">—</span>
                    </div>
                  ))}
                </div>
              </article>
            ))}
          </div>
        </Panel>
      )}
    </div>
  );
}
