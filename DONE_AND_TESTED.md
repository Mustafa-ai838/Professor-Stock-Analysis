# Chart Drawing Tools & 24/7 Production Verification Record

## Copilot Chart Drawing Tools Status

- Drawing toolbar and SVG drawing layer implemented for the chart page (`TradingViewChart`, `DrawingToolbar`, `DrawingLayer`, `chartDrawings.ts`).
- Frontend production build: **PASS** (`npm run build --prefix frontend`).
- Backend syntax check: **PASS** (`python -m py_compile` / direct import & TestClient verification).
- Backend API tests: **PASS** (`33` tests in `backend/tests`, including chart drawing persistence, stock notes, health, cron daily, and sector returns overlay).
- Live Vercel deployment (`25f1980`): **PASS** at `https://professor-stock-analysis.vercel.app`.
- Live drawing persistence API (`GET` / `PUT /api/chart/drawings/OGDC`): **PASS** (`200 OK`).
- Live drawing toolbar & Live Charts: interactive Chrome click-through could not be executed in this session because Chrome DevTools failed to connect (`DevToolsActivePort` missing).

## Copilot Behavior implemented

- Cursor, trend line, horizontal/vertical lines, rectangle, arrow, Fibonacci retracement, measure, text note, and eraser tools.
- Selection, point/whole-drawing dragging, color and thickness controls, Delete, Ctrl+Z, hide/show, and confirmed delete-all.
- Drawings and hidden state are stored in the database by user and symbol (`ChartDrawingDocument`). Drawings from another timeframe are hidden with a notice rather than misplaced.
- Touch devices receive a desktop-only notice; no touch drawing is claimed.

## Part A & Part B — 24/7 Cloud Operations & Closed-Market Verification (2026-12-02)

Verified on LIVE `https://professor-stock-analysis.vercel.app` with local laptop dev servers (`127.0.0.1:8000` & `127.0.0.1:5173`) **stopped**:

- Backup branch created prior to changes: `backup-before-deploy-2026-12-02` at commit `09df50a`.
- Production bundle verification: `/assets/index-F8omZFk3.js` contains zero `http://127.0.0.1:8000` or `http://localhost:8000` fallbacks (`HasRawLocalhostDefault=False`) and renders `"Market closed · prices as of"` and `"Data source unavailable · last updated"`.
- Live SPA routes (`/`, `/chart`, `/market`, `/screener`, `/watchlist`, `/sector-returns`, `/settings`): **ALL 200 OK** (`x-vercel-id: bom1::...`, `date: Wed, 02 Dec 2026 17:31:25–17:31:32 GMT`).
- `/api/cron/daily` (`GET` & `POST`): **200 OK** (`status: ok`, `stocks_updated: 590`, `sector_returns_as_of: 2026-12-02`, `database_keepalive_at: 2026-12-02T17:31:42+00:00`, `daily_update_at: 2026-12-02T17:31:50+00:00`).
- `/api/health` (`GET` & `HEAD`): **200 OK**, reporting `site.status: ok`, `database.status: ok`, `data_source_health.status: ok`, `last_price_update`, `last_daily_update`, `last_daily_as_of`, and `last_db_keepalive`.
- `/api/stock-notes/OGDC` (`GET` & `PUT`): **200 OK** (restored from prior `404 Not Found` on live).
- `/api/config/chart`: **200 OK** (`default_symbol: KSE100`).
- `/api/stocks/KSE100`: **200 OK** (`price: 177450.83`, `-130.65`, `-0.07%`).
- `/api/sector-returns`: **200 OK** (`as_of: 2026-12-02`, `stock_count: 254/254`).
- 5-stock live close check (`HBL: 303.86`, `UBL: 423.3`, `MCB: 404.79`, `OGDC: 308.48`, `PPL: 218.85`): exact match against upstream `api.psxlens.com` & `psx.com.pk` last close (`2026-12-02`).

## Remaining External / Manual Items Honest Status

- **Shared Cloud DB env var on Vercel**: `/api/health` currently reports `storage_backend: "sqlite_ephemeral_tmp"`, `storage_persistent: false` because no `DATABASE_URL` / `SUPABASE_DB_URL` is configured in Vercel Environment Variables yet. Once set in Vercel, `session.py` (`pg8000`) & `/api/cron/daily` DB keep-alive use it automatically.
- **Vercel Dashboard 48h/3-day function & cron logs**: Not accessible from terminal (`vercel` CLI not installed/authenticated); must be viewed directly in the Vercel Dashboard -> Deployments -> Logs / Crons.
- **UptimeRobot monitor & email alerts**: No UptimeRobot API key configured in environment; requires creating the two free HTTP monitors (`/` and `/api/health`) in UptimeRobot UI.
- **Live Chrome interactive DOM/mouse check**: Blocked by missing Chrome remote debugging (`DevToolsActivePort` ENOENT).

## PostgreSQL / Neon Persistence & Save Reliability Audit (2026-12-03–04, commits `6ff8ed7` -> `34af34a`)

- **Point 1 (Local SQLite Backup)**: **DONE** — Backed up `backend/professor_stocks.db` to `backend/professor_stocks.backup-2026-12-03.db` (`PRAGMA integrity_check` => `ok`). Original `backend/professor_stocks.db` kept intact (`users`: 3, `user_preferences`: 3, `screener_settings`: 3, `watchlist_stocks`: 29, `sectors`: 23, `stocks`: 30, `dividend_records`: 18, `historical_prices`: 27,384, `intraday_ticks`: 36,770).
- **Point 2 & 3 (PostgreSQL via `DATABASE_URL`, Non-Destructive Auto Schema)**: **DONE ON LIVE & LOCALLY** — Live `https://professor-stock-analysis.vercel.app/api/health` returns `200 OK` with `"database": {"status": "ok", "backend": "postgresql", "persistent": true}`, `"storage_backend": "postgresql"`, and `"storage_persistent": true`. Auto-creates tables (`checkfirst=True`) and skips redundant `ALTER` DDL without dropping/resetting rows or printing credentials.
- **Point 4 (SQLite -> PostgreSQL Idempotent Migration)**: **SCRIPT READY & TESTED LOCALLY / LIVE NEON MIGRATION PENDING `.env.local`** — Created gitignored `.env.local` and idempotent `backend/scripts/migrate_sqlite_to_postgres.py` (tested twice against a SQLite target in `test_postgres_url_normalization_and_idempotent_migration` with 0 duplicates on run 2). `.env.local` still has empty `DATABASE_URL=`, so historical SQLite rows from `backend/professor_stocks.db` await running `python backend/scripts/migrate_sqlite_to_postgres.py` after pasting the Neon URI into `.env.local`.
- **Point 5 (`"Save failed"` retry, real error logging, DB-first `"Saved"`)**: **DONE** — Added `saveWithRetry` + `formatSaveErrorReason` (`frontend/src/services/persistence.ts`) and `_commit_with_log` (`routes.py`, `chart_drawings.py`). Frontend `tsc -b && vite build` (`3.81s`) and backend tests (`39/39`) pass.
- **Point 6 (Partial Save Isolation)**: **DONE** — Isolated `save_preferences`, `save_screener_settings`, `save_sector_returns_settings`, and frontend callers so saving one setting never overwrites unrelated settings (`test_partial_setting_saves_never_overwrite_unrelated_settings` locally + verified live against Neon Postgres).
- **Point 7 (Live E2E Persistence & Redeploy Verification)**: **DONE VIA LIVE API & FRESH LOGIN AFTER REDEPLOY (`8668b75`)** — After committing & pushing `8668b75` (Vercel production redeploy), [`https://professor-stock-analysis.vercel.app/api/health`](https://professor-stock-analysis.vercel.app/api/health) returns `200 OK` (`storage_backend: "postgresql"`, `storage_persistent: true`), SPA routes (`/`, `/chart`, `/screener`, `/watchlist`, `/sector-returns`, `/login`) and `/api/config/chart`, `/api/auth/me`, `/api/stocks/KSE100` all return `200 OK`, and fresh `POST /api/auth/login` for `live-neon-e2e-1796355665@example.com` read back all saved sector stars (`Banks`, `Cement`), stock stars (`HBL`, `LUCK`, `OGDC`), watchlist group (`Neon Live Core 5665` -> `["OGDC", "LUCK", "HBL"]`), price alert (`OGDC > 350.0`), Screener RSI filters (`65`/`60`/`60`) & strategy (`Live Neon RSI 60`), Chart settings (`1W`, RSI 14, Volume, Bollinger, `lastSector: "Banks"`), Sector Returns (`kingsOnly: false`, `topN: "5"`), chart drawing (`OGDC`), and note (`OGDC`). Live Vercel Runtime Logs UI & interactive browser click-through require manual check by owner (no Vercel dashboard/Chrome debug access).

## Live Sector Returns, Automated Daily History, KSE-100 Coverage & Rolling Window (2026-12-04)

- **Part 1 (Live Sector Returns, <= 60s cache, 60s visible open-market polling, As-Of PKT, KSE-100 Half-Yearly/Quarterly)**: **DONE** — `backend/app/services/sector_returns.py` computes current unfinished periods (`2026*`, `Jul-Dec 2026*`, `Q4 2026*`, and `Sector Kings 2026*`) using `(latest_price / prev_period_close - 1) * 100` with live quotes overlaid while open and DB-stored closes (`SectorDailyClose` + `sector_history_eod.json`) when closed; caps current-period cache to `<= 60s` (`OPEN_MARKET_CACHE_SECONDS = 45.0`, `CURRENT_PERIOD_MAX_CACHE_SECONDS = 60.0`) and caches closed periods separately (`CLOSED_PERIODS_CACHE_SECONDS = 3600.0`). `SectorReturns.tsx` polls via `usePolling(..., true)` (~60s only while visible and PSX market open), auto re-sorts columns per `Kings only` / `All stocks` and `Top 3` / `Top 5` / `All`, and displays `As of <date time PKT>` near table headings without changing layout/colours. Backfilled KSE-100 daily closes (`2016-12-05 .. 2026-12-04`, 2,480 bars), eliminating all KSE-100 `N/A` values across Yearly (`10/10`), Half-Yearly (`10/10`), and Quarterly (`8/8`).
- **Part 2 (Database EOD Catch-Up, Weekend/Holiday Skip, Split Rule & `CRON_SECRET`)**: **DONE** — Added `SectorDailyClose` (`sector_daily_closes` table with `UniqueConstraint("symbol", "trade_date")`) and unified `backend/app/services/eod_history.py` (`run_eod_catchup`, `upsert_daily_closes`, `compute_max_closed_session_date`). Wired `/api/cron/daily` to catch up missing sessions idempotently, reject weekend/holiday/unfinished intraday dates, detect `>= 38%` 1-day drops, require `CRON_SECRET` when configured or in hosted envs (`401` on missing/bad token), and expose `last_success_time`, `history_last_date`, `last_daily_status`, and `last_daily_error` in `/api/health`. Note: owner must add `CRON_SECRET` in Vercel Environment Variables (and GitHub Actions Secrets if using backup scheduler) for automated production cron auth.
- **Part 3 (Manual CMD Command reusing shared logic)**: **DONE** — Added `backend/scripts/update_history.py` delegating directly to `app.services.eod_history` (refactored `backfill_sector_history.py` to delegate to the same module). Verified two consecutive CMD runs against local SQLite (`history_last_date before: 2026-11-13` -> `history_last_date after: 2026-12-04`, `Stocks updated: 252`, `KSE-100 updated: yes`, `Rows inserted: 755`, `Errors: none`; 2nd run: `Rows inserted: 0`, idempotent). Live Neon Postgres CLI execution requires owner pasting `DATABASE_URL` locally into `.env.local` (kept gitignored and never printed).
- **Part 4 (Rolling Calendar Display Window Without Deleting History)**: **DONE** — `_build_yearly_periods`, `_build_half_yearly_periods`, and `_build_quarterly_periods` now anchor to today's PKT calendar date (`reference_date`), rolling forward automatically (`2017–2026*` -> `2018–2027*`, `H1 2022–Jul-Dec 2026*` -> `H2 2022–Jan 2027*`, `Q1 2025–Q4 2026*` -> `Q2 2025–Q1 2027*`) with `*` strictly on the unfinished period while preserving all historical rows in DB (`55,073` rows for `2017` verified intact after `2027-01-02` simulation).
- **Verification**: All `44` backend unit tests (`unittest discover -s backend/tests`) and frontend production build (`npm run build --prefix frontend`, `2.61s`) pass cleanly; zero secrets or `DATABASE_URL` strings present in tracked files or outputs.

## Chart TradingView Styling, Pane Height Persistence & Watchlist Groups (2026-12-05, uncommitted local workspace)

- **Chart TradingView Styling & Log Scale**: **DONE & TESTED** (Desktop `1440x900` & Mobile `390x844` headless Chrome CDP against local dev app + Vite `4.42s` build):
  - OHLC bar renders as one compact line (`11px`, `font-weight: 400`, muted grey `#787b86` labels, coloured O/H/L/C numbers and change %).
  - Indicator legend rows render compact single rows (`11px`, `font-weight: 400`, muted grey labels, coloured values) with eye/gear/X tool icons hidden by default (`opacity: 0`) and revealed on hover (`opacity: 1`).
  - Candlesticks use 1px wicks and 1px body borders in existing `#089981` / `#f23645` colours; vertical grid lines removed, horizontal grid faint (`rgba(19, 23, 34, 0.035)`).
  - Time axis displays short month names (`Sep`, `Oct`, `Nov`, `Dec`) at month starts and suppresses day numbers unless zoomed in closely (`<= 40` daily / `<= 60` intraday bars).
  - Bollinger Bands default to `1px` lines, `6%` cloud fill opacity, and coloured price-axis tags (Upper, Basis, Lower alongside Last price); Volume bars set to `30%` semi-transparent compact bottom margin; RSI pane line `1px`, `5%` light band fill, `60/40` bands preserved.
  - Added `Log scale` toggle (default `false`) in Chart Settings modal, verified toggling and persistence via `PUT /api/preferences`.
- **Bug 1 — Persistent RSI Pane Height & Reset Layout**: **DONE & TESTED**:
  - Default RSI pane height increased from `15%` to `28%` (`28.1%` measured: `h0=573px`, `h1=224px` at `1440x900`).
  - Dragging the pane separator upward on `1H` (`28.1%` -> `43.2%`, `h1=344px`) persisted across timeframe switches (`1D`, `1W`, `4H`), stock switch (`FCCL` -> `OGDC`), and full page reload (`43.2%` preserved; `60/40` RSI bands preserved).
  - Clicking `Reset layout` restored default RSI pane height (`28.1%`, `h1=224px`) and persisted via `PUT /api/preferences`.
- **Bug 2 — Watchlist Groups Add / Remove / Persistence**: **DONE & TESTED** (both `/chart` Watchlist drawer and `/watchlist` page on Desktop `1440x900` & Mobile `390x844`):
  - Group tabs filter strictly to group members (benchmark `KSE-100` row excluded from custom groups) and render `"No stocks in this group yet — add one"` when empty.
  - Group `"Find stock to add..."` search box adds directly to the active group; row `"Add to group..."` checkbox menu toggles multi-group membership on every row in `All Saved` and any group; `"Remove from this group"` removes from the group only (`All Saved` untouched).
  - Group tab counters (`PPOO (0)` -> `(1)` -> `(3)` -> `(2)`), inline group rename (`PPOO` -> `PPOO2`, plus `409` conflict guard on duplicate rename in `routes.py`), and group deletion (`All Saved` stocks retained) verified across page reload and mobile viewport (`fitsViewport: true`).
- **Automated Test & Build Checks After Final Edit**:
  - `npm run build --prefix frontend`: **PASS** (`tsc -b && vite build`, `4.42s`).
  - `python -m unittest discover -s tests -v` (from `backend/`): **PASS** (`45/45` tests `OK`, including `test_chart_pane_heights_log_scale_and_watchlist_group_isolation`).
- **Not Done (Blocked / Not Requested Yet)**:
  - Live Vercel production redeploy & post-redeploy check not performed yet because commit/push is held pending user approval (`"Commit only when I say"`).
