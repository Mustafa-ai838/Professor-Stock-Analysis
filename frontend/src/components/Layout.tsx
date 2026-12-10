import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  BarChart3,
  BriefcaseBusiness,
  Check,
  Crown,
  BookOpen,
  Filter,
  LayoutDashboard,
  Newspaper,
  PieChart,
  Search,
  Moon,
  Settings,
  Star,
  Sun,
  TrendingUp,
} from "lucide-react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  formatDataUnavailableLabel,
  formatMarketClosedLabel,
  formatMarketTimestamp,
  formatNumber,
} from "./ui";
import { api } from "../services/api";
import { useAuth } from "../services/auth";
import { formatTimeHHMM, refreshMarketSchedule, useMarketSchedule, usePolling } from "../hooks/usePolling";
import { useSaveBadge } from "../services/persistence";
import type { MarketOverview, Stock } from "../types";

const navItems = [
  { to: "/", label: "Home", sidebarLabel: "Dashboard", icon: LayoutDashboard, end: true },
  { to: "/chart", label: "Chart", sidebarLabel: "Chart", icon: TrendingUp, badge: "New" },
  { to: "/market", label: "Market", sidebarLabel: "Market", icon: BarChart3 },
  { to: "/screener", label: "Screener", sidebarLabel: "Screener", icon: Filter },
  { to: "/watchlist", label: "Watchlist", sidebarLabel: "Watchlist", icon: Star },
  { to: "/stock-analysis", label: "Stock Analysis", sidebarLabel: "Stock Analysis", icon: Activity },
  { to: "/sectors", label: "Sector Analysis", sidebarLabel: "Sector Analysis", icon: PieChart },
  { to: "/sector-returns", label: "Sector Returns", sidebarLabel: "Sector Returns", icon: Crown },
  { to: "/journal", label: "Journal", sidebarLabel: "Journal", icon: BookOpen },
  { to: "/news", label: "News", sidebarLabel: "News", icon: Newspaper },
  { to: "/portfolio", label: "Portfolio", sidebarLabel: "Portfolio", icon: BriefcaseBusiness },
  { to: "/settings", label: "Settings", sidebarLabel: "Settings", icon: Settings },
];

export function Layout() {
  const schedule = useMarketSchedule();
  const [headerRefreshFailedAt, setHeaderRefreshFailedAt] = useState<string | null>(null);
  const [overview, setOverview] = useState<MarketOverview | null>(null);
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState<Stock[]>([]);
  const { email: account, signOut: clearAuthSession } = useAuth();
  const [searchOpen, setSearchOpen] = useState(false);

  // Global TradingView-style top chart search bar (separate from Watchlist search)
  const [globalQuery, setGlobalQuery] = useState("");
  const [globalMatches, setGlobalMatches] = useState<Stock[]>([]);
  const [globalSearchOpen, setGlobalSearchOpen] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">(() => (localStorage.getItem("psa_theme") as "light" | "dark") || "dark");
  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("psa_theme", theme);
  }, [theme]);
  const [catalogStocks, setCatalogStocks] = useState<Stock[]>(() => api.getCachedStockCatalog() ?? []);
  const globalSearchRef = useRef<HTMLDivElement | null>(null);
  const globalInputRef = useRef<HTMLInputElement | null>(null);

  const navigate = useNavigate();
  const location = useLocation();
  const saveBadge = useSaveBadge();

  const isChartPage = location.pathname === "/chart" || location.pathname === "/market";

  function renderSaveBadge(lightMode: boolean) {
    if (saveBadge.status === "idle") return null;
    return (
      <span
        className={`psa-save-pill ${lightMode ? "is-light" : "is-dark"} is-${saveBadge.status}`}
        role="status"
        aria-live="polite"
        title={saveBadge.label || "Saved"}
      >
        {saveBadge.status === "saved" && <Check size={11} />}
        <span>{saveBadge.label || "Saved"}</span>
      </span>
    );
  }

  const refreshHeader = useCallback(async () => {
    const nextSchedule = await refreshMarketSchedule(true);
    if (isChartPage) {
      setHeaderRefreshFailedAt(nextSchedule.apiOnline === false ? formatTimeHHMM() : null);
      return;
    }
    try {
      const data = await api.overview();
      setOverview(data);
      setHeaderRefreshFailedAt(nextSchedule.apiOnline === false ? formatTimeHHMM() : null);
    } catch {
      setHeaderRefreshFailedAt(formatTimeHHMM());
    }
  }, [isChartPage]);

  usePolling(refreshHeader);

  const apiOnline = schedule.apiOnline;
  const dataStatus = schedule.dataStatus;
  const marketStatus = schedule.marketStatus;
  const marketHoursLabel = `${schedule.marketHours.open}–${schedule.marketHours.close} Mon–Thu, ${schedule.marketHours.open}–${schedule.marketHours.friday_close || "16:30"} Fri PKT`;
  const statusPillTitle = `PSX Market Feed · ${
    schedule.marketIsOpen
      ? `Refreshing every ${schedule.pollIntervalSeconds}s`
      : `Stopped (Market closed; ${marketHoursLabel})`
  }`;
  const statusPillOnline = Boolean(apiOnline) && !headerRefreshFailedAt && !schedule.dataSourceUnavailable;
  const statusPillLabel = headerRefreshFailedAt
    ? `Could not refresh · ${headerRefreshFailedAt}`
    : schedule.dataSourceUnavailable
    ? "Data source unavailable"
    : apiOnline
    ? schedule.marketIsOpen
      ? dataStatus
      : "Market closed"
    : apiOnline === false
    ? "API Offline"
    : "Connecting";

  useEffect(() => {
    if (query.trim().length < 1) { setMatches([]); return; }
    let active = true;
    const timer = window.setTimeout(() => {
      api.stocks(query.trim()).then((result) => { if (active) setMatches(result.items.slice(0, 10)); }).catch(() => { if (active) setMatches([]); });
    }, 180);
    return () => { active = false; window.clearTimeout(timer); };
  }, [query]);

  // Load full catalog once for 0ms instant global search while typing
  useEffect(() => {
    if (catalogStocks.length > 0) return;
    let active = true;
    api.stocks("", "", 1000).then((res) => {
      if (active && res.items?.length) setCatalogStocks(res.items);
    }).catch(() => {});
    return () => { active = false; };
  }, [catalogStocks.length]);

  // Ctrl+K / Cmd+K shortcut + click outside handler for Global Chart Search
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        globalInputRef.current?.focus();
        globalInputRef.current?.select();
        setGlobalSearchOpen(true);
      }
    };
    const onMouseDown = (e: MouseEvent) => {
      if (globalSearchRef.current && !globalSearchRef.current.contains(e.target as Node)) {
        setGlobalSearchOpen(false);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, []);

  // Instant suggestions as user types in Global Search Bar
  useEffect(() => {
    const term = globalQuery.trim().toLowerCase();
    if (!term) {
      setGlobalMatches([]);
      return;
    }
    if (catalogStocks.length > 0) {
      const scored = catalogStocks
        .filter((s) => s.symbol.toLowerCase().includes(term) || s.name.toLowerCase().includes(term))
        .sort((a, b) => {
          const sa = a.symbol.toLowerCase();
          const sb = b.symbol.toLowerCase();
          const ra = sa === term ? 0 : sa.startsWith(term) ? 1 : sa.includes(term) ? 2 : 3;
          const rb = sb === term ? 0 : sb.startsWith(term) ? 1 : sb.includes(term) ? 2 : 3;
          return ra !== rb ? ra - rb : sa.localeCompare(sb);
        })
        .slice(0, 10);
      setGlobalMatches(scored);
      return;
    }
    let active = true;
    const timer = window.setTimeout(() => {
      api.stocks(globalQuery.trim(), "", 15).then((res) => {
        if (active) setGlobalMatches((res.items ?? []).slice(0, 10));
      }).catch(() => { if (active) setGlobalMatches([]); });
    }, 100);
    return () => { active = false; window.clearTimeout(timer); };
  }, [globalQuery, catalogStocks]);

  function openChartFromGlobalSearch(sym: string) {
    const upper = sym.trim().toUpperCase();
    if (!upper) return;
    api.prefetchStock(upper);
    setGlobalQuery("");
    setGlobalMatches([]);
    setGlobalSearchOpen(false);
    navigate(`/chart?symbol=${encodeURIComponent(upper)}`);
  }

  function renderGlobalSearchBar(lightMode: boolean) {
    return (
      <div
        ref={globalSearchRef}
        className={`global-chart-search ${lightMode ? "is-light" : "is-dark"}`}
      >
        <Search size={13} className="global-chart-search-icon" />
        <input
          ref={globalInputRef}
          type="text"
          value={globalQuery}
          onChange={(e) => {
            setGlobalQuery(e.target.value);
            setGlobalSearchOpen(true);
          }}
          onFocus={() => setGlobalSearchOpen(true)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && globalMatches[0]) {
              e.preventDefault();
              openChartFromGlobalSearch(globalMatches[0].symbol);
            } else if (e.key === "Escape") {
              setGlobalSearchOpen(false);
              globalInputRef.current?.blur();
            }
          }}
          placeholder="Search (Ctrl+K)"
          aria-label="Global stock chart search"
        />
        {globalQuery && (
          <button
            type="button"
            className="global-chart-search-clear"
            onClick={() => {
              setGlobalQuery("");
              setGlobalMatches([]);
              globalInputRef.current?.focus();
            }}
            aria-label="Clear stock search"
          >
            ×
          </button>
        )}
        {globalSearchOpen && globalQuery.trim().length > 0 && (
          <div className="global-chart-search-dropdown" role="listbox" aria-label="Stock chart search results">
            {globalMatches.length === 0 ? (
              <div className="global-chart-search-empty">No matching PSX stock</div>
            ) : (
              globalMatches.map((stk) => (
                <button
                  key={stk.symbol}
                  type="button"
                  role="option"
                  className="global-chart-search-item"
                  onMouseEnter={() => api.prefetchStock(stk.symbol)}
                  onClick={() => openChartFromGlobalSearch(stk.symbol)}
                >
                  <span className="gcs-left">
                    <b>{stk.symbol}</b>
                    <small>{stk.name}</small>
                  </span>
                  <span className="gcs-right">
                    <span className="gcs-price">{stk.price > 0 ? formatNumber(stk.price) : "—"}</span>
                    <span className={stk.change_pct >= 0 ? "positive" : "negative"}>
                      {stk.change_pct > 0 ? "+" : ""}{stk.change_pct.toFixed(2)}%
                    </span>
                  </span>
                </button>
              ))
            )}
          </div>
        )}
      </div>
    );
  }

  function signOut() {
    clearAuthSession();
    navigate("/");
  }

  if (isChartPage) {
    return (
      <div className="chart-view-shell tv-light-shell">
        {/* Clean Light TradingView Header Shell (preserves site navigation without dark frame) */}
        <header className="chart-topbar tv-light-topbar">
          <Link to="/" className="brand tv-light-brand">
            <div className="brand-mark">
              <BarChart3 size={14} />
            </div>
            <span>Professor <b>Stock Analysis</b></span>
          </Link>

          {renderGlobalSearchBar(true)}

          <nav className="chart-topbar-nav" aria-label="Chart navigation">
            <NavLink to="/" end className="chart-topbar-pill tv-light-nav-link">
              <LayoutDashboard size={13} />
              <span>Home</span>
            </NavLink>
            <NavLink
              to="/chart"
              className={({ isActive }) =>
                `chart-topbar-pill tv-light-nav-link ${isActive || location.pathname === "/market" ? "active" : ""}`
              }
            >
              <TrendingUp size={13} />
              <span>Chart</span>
            </NavLink>
            <NavLink to="/screener" className="chart-topbar-pill tv-light-nav-link">
              <Filter size={13} />
              <span>Screener</span>
            </NavLink>
            <NavLink to="/watchlist" className="chart-topbar-pill tv-light-nav-link">
              <Star size={13} />
              <span>Watchlist</span>
            </NavLink>
            <NavLink to="/stock-analysis" className="chart-topbar-pill tv-light-nav-link">
              <Activity size={13} />
              <span>Stock Analysis</span>
            </NavLink>
            <NavLink to="/sector-returns" className="chart-topbar-pill tv-light-nav-link">
              <Crown size={13} />
              <span>Sector Returns</span>
            </NavLink>
            <NavLink
              to="/journal"
              className={({ isActive }) =>
                `chart-topbar-pill tv-light-nav-link ${isActive || location.pathname.startsWith("/trading-journal") ? "active" : ""}`
              }
            >
              <BookOpen size={13} />
              <span>Journal</span>
            </NavLink>
          </nav>

          <div className="topbar-actions">
            {renderSaveBadge(true)}
            <div
              className={`tv-status-pill ${statusPillOnline ? "online" : "offline"}`}
              title={statusPillTitle}
            >
              <span />
              {statusPillLabel}
            </div>
            <button className="icon-button tv-light-icon-btn" title="Toggle theme" onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}>
              {theme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
            </button>
            <Link to="/settings" className="icon-button tv-light-icon-btn" title="Settings">
              <Settings size={16} />
            </Link>
            {account ? (
              <button
                onClick={signOut}
                className="user-avatar-badge"
                title={`Signed in as ${account}. Click to sign out.`}
              >
                {account.charAt(0).toUpperCase()}
              </button>
            ) : (
              <Link to="/login" className="user-avatar-badge" title="Sign In">
                P
              </Link>
            )}
          </div>
        </header>

        <main className="chart-view-main tv-light-main">
          <Outlet />
        </main>
      </div>
    );
  }

  return (
    <div className="app-shell">
      {/* Top Header Bar */}
      <header className="topbar">
        <Link to="/" className="brand">
          <div className="brand-mark">
            <BarChart3 size={20} />
          </div>
          <span>Professor <b>Stock Analysis</b></span>
        </Link>

        {renderGlobalSearchBar(false)}

        {/* Top pill navigation menu */}
        <nav className="main-nav" aria-label="Main navigation">
          {navItems.map(({ to, label, icon: Icon, badge, end }) => (
            <NavLink
              key={label}
              to={to}
              end={end}
              className={({ isActive }) =>
                `nav-link ${
                  isActive ||
                  (label === "Stock Analysis" && location.pathname.startsWith("/stocks/")) ||
                  (label === "Journal" && location.pathname.startsWith("/trading-journal"))
                    ? "active"
                    : ""
                }`
              }
            >
              <Icon size={15} />
              <span>{label}</span>
              {badge && <span className="nav-badge-new">{badge}</span>}
            </NavLink>
          ))}
        </nav>

        {/* Topbar right actions */}
        <div className="topbar-actions">
          {renderSaveBadge(false)}
          <div
            className={`api-status ${statusPillOnline ? "online" : apiOnline === false || headerRefreshFailedAt ? "offline" : ""}`}
            title={statusPillTitle}
          >
            <span />
            {statusPillLabel}
          </div>
          <Link to="/settings" className="icon-button" title="Settings">
            <Settings size={16} />
          </Link>
          {account ? (
            <button
              onClick={signOut}
              className="user-avatar-badge"
              title={`Signed in as ${account}. Click to sign out.`}
            >
              {account.charAt(0).toUpperCase()}
            </button>
          ) : (
            <Link to="/login" className="user-avatar-badge" title="Sign In">
              P
            </Link>
          )}
        </div>
      </header>

      {/* Main Body Container with Left Sidebar & Content */}
      <div className="layout-body">
        {/* Left Sidebar */}
        <aside className="left-sidebar">
          <nav className="sidebar-nav">
            {navItems.map(({ to, sidebarLabel, icon: Icon, badge, end }) => (
              <NavLink
                key={sidebarLabel}
                to={to}
                end={end}
                className={({ isActive }) =>
                  `sidebar-link ${
                    isActive ||
                    (sidebarLabel === "Stock Analysis" && location.pathname.startsWith("/stocks/")) ||
                    (sidebarLabel === "Journal" && location.pathname.startsWith("/trading-journal"))
                      ? "active"
                      : ""
                  }`
                }
              >
                <Icon size={17} />
                <span>{sidebarLabel}</span>
                {badge && <span className="nav-badge-new">{badge}</span>}
              </NavLink>
            ))}
          </nav>

          {/* Sidebar market-data notice */}
          <div className="sidebar-market-widget">
            <div className="market-status-header">
              <span className="live-dot" />
              <span className="status-label">Market Status</span>
              <span className="status-badge-open">{marketStatus === "MARKET CLOSED" ? "CLOSED" : "OPEN"}</span>
            </div>
            <div className="market-time">
              {schedule.dataSourceUnavailable
                ? formatDataUnavailableLabel(overview?.last_updated ?? schedule.lastUpdated)
                : !schedule.marketIsOpen
                ? formatMarketClosedLabel(overview?.last_updated ?? schedule.lastUpdated)
                : (overview?.last_updated ?? schedule.lastUpdated)
                ? `Updated ${formatMarketTimestamp((overview?.last_updated ?? schedule.lastUpdated) as string)} PKT`
                : "Connecting to market feed…"}
            </div>
            <div className="sidebar-psx-info">
              <div className="psx-label">KSE-100 Index</div>
              <div className="psx-value">
                {overview?.index?.value != null ? formatNumber(overview.index.value) : "—"}
              </div>
              <div className={`psx-change ${(overview?.index?.change ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                {overview?.index?.change != null
                  ? `${overview.index.change >= 0 ? "▲ +" : "▼ "}${formatNumber(Math.abs(overview.index.change))}${
                      overview.index.change_pct != null
                        ? ` (${overview.index.change_pct >= 0 ? "+" : ""}${overview.index.change_pct.toFixed(2)}%)`
                        : ""
                    }`
                  : "—"}
              </div>
            </div>
            <div className="psx-badge-graphic">
              <div className="psx-logo-hex">
                <svg className="psx-svg-emblem" viewBox="0 0 100 100" fill="none" xmlns="http://www.w3.org/2000/svg">
                  <circle cx="50" cy="50" r="44" stroke="#059669" strokeWidth="2" strokeDasharray="4 2" />
                  <circle cx="50" cy="50" r="38" fill="#042018" stroke="#10b981" strokeWidth="2.5" />
                  <path d="M35 62V42M50 62V34M65 62V46" stroke="#34d399" strokeWidth="5" strokeLinecap="round" />
                  <path d="M32 40L49 28L68 37" stroke="#10b981" strokeWidth="2.5" strokeLinecap="round" />
                </svg>
                <div className="psx-logo-text">PSX</div>
              </div>
            </div>
          </div>
        </aside>

        {/* Right Content Area */}
        <div className="content-area">
          {/* Quick Search Strip */}
          <div className="sub-search-strip">
            <div className="search-control">
              <Search size={15} />
              <input
                value={query}
                onChange={(event) => { setQuery(event.target.value); setSearchOpen(true); }}
                onFocus={() => setSearchOpen(true)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && matches[0]) {
                    navigate(`/stocks/${matches[0].symbol}`);
                    setQuery("");
                    setSearchOpen(false);
                  }
                }}
                placeholder="Search PSX symbol or company (e.g. OGDC, HBL, LUCK)…"
                aria-label="Search stocks"
              />
              {query && (
                <button onClick={() => { setQuery(""); setSearchOpen(false); }} aria-label="Clear search">
                  ×
                </button>
              )}
              {searchOpen && matches.length > 0 && (
                <div className="search-results">
                  {matches.map((stock) => (
                    <button
                      key={stock.symbol}
                      onClick={() => {
                        navigate(`/stocks/${stock.symbol}`);
                        setQuery("");
                        setSearchOpen(false);
                      }}
                    >
                      <b>{stock.symbol}</b>
                      <span>{stock.name}</span>
                      <span className={stock.change_pct >= 0 ? "positive" : "negative"}>
                        {stock.change_pct > 0 ? "+" : ""}{stock.change_pct.toFixed(2)}%
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>
            <div className="market-session-pill">
              <span className="status-dot-green" /> Pakistan Stock Exchange · Real-Time Insights (PSX Live Feed)
            </div>
          </div>

          <main className="main-content" onClick={() => { if (searchOpen) setSearchOpen(false); }}>
            <Outlet />
          </main>

          <footer className="site-footer">
            <span><b>Professor Stock Analysis</b> — Professional PSX Research Platform</span>
            <span>Verified PSX market data · Not financial advice</span>
          </footer>
        </div>
      </div>

      {/* Bottom Sticky Navigation Bar matching Reference Image */}
      <nav className="bottom-nav-bar" aria-label="Bottom Navigation">
        {navItems
          .filter((item) => item.label !== "News")
          .map(({ to, label, icon: Icon, badge, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) =>
                `bottom-nav-link ${
                  isActive || (label === "Journal" && location.pathname.startsWith("/trading-journal")) ? "active" : ""
                }`
              }
            >
              <Icon size={14} />
              <span>{label}</span>
              {badge && <span className="nav-badge-new">{badge}</span>}
            </NavLink>
          ))}
      </nav>
    </div>
  );
}
