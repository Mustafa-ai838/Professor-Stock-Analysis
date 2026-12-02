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

### Required User Action for Shared Persistent DB & Uptime Alerts
- Set `DATABASE_URL` (e.g. free Neon or Supabase Postgres connection string) in **Vercel Dashboard -> Project Settings -> Environment Variables** (`Production` + `Preview`) and `.env` locally — `/api/health` currently shows `storage_backend: "sqlite_ephemeral_tmp"` on Vercel until `DATABASE_URL` is added.
- Configure free **UptimeRobot** monitors for `https://professor-stock-analysis.vercel.app/` and `https://professor-stock-analysis.vercel.app/api/health` with email alert contact enabled.
