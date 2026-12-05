# Engineering Handoff — Chart Drawing Tools & 24/7 Vercel Deployment

## 1. Chart Drawing Tools (Copilot)

- The drawing toolbar is attached to `TradingViewChart` and implemented in `DrawingLayer.tsx`, `DrawingToolbar.tsx`, `drawingTools.css`, and `chartDrawings.ts`.
- `ChartDrawingDocument` stores one JSON document per user and stock symbol under `/api/chart/drawings/{symbol}` (`api/chart_drawings.py` + `routes.py`).
- Drawings store source timeframe and time/price points; coarse-pointer touch devices show a desktop-only notice so chart scrolling/pinching stays intact.

## 2. 24/7 Serverless Architecture & Closed/Outage Resilience

### Root causes identified & fixed
1. **Local background collector & manual scripts**: `backend/app/main.py` runs `run_collector_loop()` only on long-lived local `uvicorn` (cannot run on Vercel serverless), and daily updates (`backfill_sector_history.py`, `calculate_sector_kings.py`) had no cloud cron (`vercel.json` / `frontend/vercel.json` lacked `crons` and `.github/workflows` was missing).
2. **Dev `.env` `VITE_API_URL` risk**: `frontend/.env` defines `VITE_API_URL=http://127.0.0.1:8000/api` for local dev. `resolveApiBaseUrl()` in `frontend/src/services/api.ts` (shared by `chartDrawings.ts`) now strips any `localhost`/`127.0.0.1` `VITE_API_URL` in production builds (`import.meta.env.PROD`), always defaulting to `"/api"`.
3. **Ephemeral Vercel cold-start cache & DB fallback**: Added `MarketSnapshot` & `SystemJobStatus` ORM tables (`models/user_data.py`) and `services/market_state.py`. Every successful `/api/market/overview`, `/api/quotes`, `/api/stocks`, and `/api/cron/daily` saves real closes/quotes; if upstream fails, endpoints return saved real prices tagged `freshness_status: "UNAVAILABLE"` / `data_source_unavailable: true` instead of crashing or showing simulated data.
4. **Missing `/api/stock-notes/{symbol}` & stale Sector Returns**: Restored `GET`/`PUT /api/stock-notes/{symbol}` in `routes.py` and fixed `services/sector_returns.py` (`_extract_bundle_overlay`) where `bundle["stocks"]` (a `list[dict]`) was mistakenly treated as a `dict` and `KSE100` was not read from `bundle["board"]["indices"]`, advancing `/api/sector-returns` to `as_of: 2026-12-02`.
5. **Removed hardcoded fake numbers on Dashboard & Layout**: Replaced hardcoded fallback index (`123,456.78`, `177873.87`, `Math.sin` chart candles, fake top gainers/losers/sectors/RSI/dividend placeholders) with real data or honest `"—"` states plus consistent banners: `"Market closed · prices as of <date & time> PKT"` and `"Data source unavailable · last updated <date & time> PKT"`.

### Cloud Scheduling & Monitoring
- **Vercel Cron** (`vercel.json` & `frontend/vercel.json`): `GET /api/cron/daily` scheduled at `0 12 * * *` (17:00 PKT daily, matching Vercel Hobby's 1x/day limit per cron).
- **GitHub Actions backup scheduler** (`.github/workflows/daily-psx-update.yml`): triggers `GET /api/cron/daily` and `GET /api/health` daily at `12:15 UTC` (17:15 PKT).
- **`/api/health` (`GET` & `HEAD`)**: Verifies site, database (`SELECT 1`), and upstream `PSX_LENS` status, and reports `last_price_update`, `last_daily_update`, `last_daily_as_of`, `last_db_keepalive`, and `storage_backend`.

## 3. PostgreSQL / Neon & Persistence Hardening (Commit `6ff8ed7`)

- **Database driver & URL handling**: Root `requirements.txt` now includes `pg8000>=1.31.2,<2.0`. `backend/app/database/session.py` (synced to `frontend/app/database/session.py`) sanitizes surrounding quotes / `psql ` prefixes, coerces unavailable `postgresql+*` drivers to `pg8000`, configures TLS (`ssl_context`, `timeout=10`), strips unsupported query params (`sslmode`, `channel_binding`, `pgbouncer`, `supa`, `connect_timeout`, `schema`, etc.), and uses `NullPool` when `VERCEL` is set.
- **Idempotent migration script**: `backend/scripts/migrate_sqlite_to_postgres.py` safely copies `sectors`, `stocks`, `dividend_records`, `users`, `user_preferences`, `screener_settings`, `watchlist_stocks`, `watchlist_groups`, `watchlist_group_items`, `price_alerts`, `portfolio_holdings`, `stock_notes`, and `chart_drawing_documents` (plus optional `--include-history`) without duplicates and resets PostgreSQL serial sequences (`setval`). Never prints or logs `DATABASE_URL`.
- **Save reliability & isolation**: Frontend `saveWithRetry` (`frontend/src/services/persistence.ts`) writes DB first, retries transient failures once, logs the real cause (`console.error`), updates local cache and `"Saved"` only after DB success, and exposes `"Save failed: <reason>"`. Backend `_commit_with_log` (`routes.py`, `chart_drawings.py`) logs server DB errors cleanly and isolates partial preference/screener/sector-returns saves.

### Live Neon Status & Optional Local Data Migration
- **Live PostgreSQL Active**: `/api/health` on `https://professor-stock-analysis.vercel.app` now returns `200 OK` (`storage_backend: "postgresql"`, `storage_persistent: true`).
- **Local SQLite Migration (if old local rows need copying to Neon)**: Paste the Neon `postgresql://...` URI into gitignored `.env.local` (`DATABASE_URL=...`) and run `python backend/scripts/migrate_sqlite_to_postgres.py`.
- **Runtime Logs Check**: Inspect any future `5xx` or DB write logs directly under **Vercel Dashboard -> Deployments -> latest deployment -> Logs (Runtime Logs)** (`routes.py` and `chart_drawings.py` log sanitized save exceptions via `_commit_with_log`).

## 4. Sector Returns Live Calculation, Automated EOD Catch-Up & Rolling Window

- **Shared EOD Service & Table**: `backend/app/models/stock.py` adds `SectorDailyClose` (`sector_daily_closes`, `UniqueConstraint("symbol", "trade_date")`, `BigInteger` volume). `backend/app/services/eod_history.py` (synced to `frontend/app/services/eod_history.py`) centralizes Yahoo/PSX Lens/`psxdata-api` KSE-100 fetchers, weekend/holiday filtering, split detection (`>= 38%` drop), idempotent batch upsert, and catch-up (`run_eod_catchup`). Both `backend/scripts/backfill_sector_history.py` and `backend/scripts/update_history.py` reuse this module.
- **Live Calculation & Caching (`sector_returns.py`)**: Unfinished period returns use live quotes while PSX market is open and DB-stored EOD closes when closed. Current-period cache is capped at `<= 60s` (`OPEN_MARKET_CACHE_SECONDS = 45.0`); finished periods are cached separately (`3600s`). Calendar rolling window (`_build_yearly_periods`, `_build_half_yearly_periods`, `_build_quarterly_periods`) shifts automatically on Jan 1 / half-year / quarter boundaries without trimming stored history.
- **Frontend (`SectorReturns.tsx`)**: Uses `usePolling` to re-fetch ~60s only while the tab is visible and market is open, re-sorts dynamically per `Kings only`/`All stocks` & `Top 3`/`Top 5`/`All`, and displays `As of <date time PKT>` near panel titles.
- **Cron & Health Security (`routes.py`)**: `/api/cron/daily` requires `CRON_SECRET` when configured or when running on hosted environments (`VERCEL`, `RENDER`, `RAILWAY_ENVIRONMENT`) and rejects unauthorized callers with `401`. `/api/health` exposes `last_success_time`, `history_last_date`, `last_daily_status`, and `last_daily_error`.
- **Owner Action Required for Cloud Cron**: Ensure `CRON_SECRET` is configured in Vercel Environment Variables (Vercel automatically passes `Authorization: Bearer $CRON_SECRET` to cron runs) and optionally in GitHub Repository Secrets (`CRON_SECRET`) for the `.github/workflows/daily-psx-update.yml` workflow.

## 5. Chart TradingView Styling, Pane Height Persistence & Watchlist Groups

- **Chart Styling & Log Scale (`TradingViewChart.tsx`, `indicatorsMath.ts`, `IndicatorModals.tsx`, `index.css`)**:
  - Updated `DEFAULT_INDICATORS_STATE` and v3 preference migration (`SETTINGS_VERSION = 3` in `chartConfig.ts`) for `1px` candle borders/wicks, `1px` Bollinger/RSI lines, `6%` BB cloud fill, `30%` compact volume bars, and no vertical grid lines (`rgba(19, 23, 34, 0.035)` faint horizontal grid), while preserving existing `60/40` RSI band values and user custom colours.
  - Configured `tickMarkFormatter` (`month` names at month starts; `day` numbers shown only when zoomed in) and enabled coloured BB price-axis tags (`Upper`, `Basis`, `Lower`).
  - Added `Chart Settings` tab in `IndicatorModals.tsx` (`SettingsTarget = { kind: "chart" }`) with `Log scale` (`PriceScaleMode.Logarithmic`) and `Reset layout`.
- **RSI Pane Height Persistence (`TradingViewChart.tsx`, `Market.tsx`)**:
  - Default RSI pane stretch factor raised from `0.15` to `DEFAULT_RSI_HEIGHT_RATIO = 0.28` (~28%).
  - Dragging the pane separator captures measured pane heights on pointer release, updates `paneHeights.rsiRatio` in `chart_settings` (`PUT /api/preferences` via `saveWithRetry` + scoped `localStorage`), and applies `logScale` / `rsiHeightRatio` in-place via lightweight effects without losing height on timeframe/symbol/indicator changes or reloads.
- **Watchlist Groups (`GroupMembershipMenu.tsx`, `Market.tsx`, `Watchlist.tsx`, `backend/app/api/routes.py` / `frontend/app/api/routes.py`)**:
  - Added shared viewport-clamped `GroupMembershipMenu` popover (`Add to group...` checkboxes + inline create + `"Remove from this group"`) on every row across both `All Saved` and custom groups on `/chart` and `/watchlist`.
  - Fixed custom group views to resolve catalog/live-quoted stocks even outside `All Saved`, hide the pinned `KSE-100` benchmark row inside custom groups, show `"No stocks in this group yet — add one"` when empty, wire `"Find stock to add..."` to the active group, support inline group rename (with `409` duplicate-name guard in `PATCH /api/watchlist/groups/{group_id}`), and keep `All Saved` intact when deleting groups or removing group items.
- **Pending Commit/Deploy**: All edits above remain uncommitted locally as requested (`Commit only when I say`).
