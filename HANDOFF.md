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

### Required Next Steps to Unblock Live Migration & Logs
1. Fix Vercel Production `DATABASE_URL`: `/api/health` currently reports `ValueError: Unsupported DATABASE_URL format (scheme=none, len=80, has_at=False)`. Replace that 80-character value in **Vercel Dashboard -> Project Settings -> Environment Variables -> `DATABASE_URL` (Production)** with the full **PostgreSQL Connection String** from Neon Console -> Connect (must start with `postgresql://` and include `@...neon.tech/...`), then redeploy.
2. Run `backend/scripts/migrate_sqlite_to_postgres.py` against that Neon `postgresql://...` connection string to populate Neon with all backed-up data from `backend/professor_stocks.db`.
3. Re-test `/api/health` (`storage_backend: "postgresql"`, `storage_persistent: true`) and live save flows across reload, redeploy, and another browser.
