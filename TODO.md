# Professor Stock Analysis — Task Status

Live URL: https://professor-stock-analysis.vercel.app

- [x] **(a) Every stock in every list refreshes live** — **DONE:** `/api/quotes` fetches all 470 catalog symbols in 1 batched request, polls every 60s when market is open. Live PSX overlay added (`2026-11-30`): when PSX Lens is behind (stale 2026-11-27 data), backend now fetches `https://www.psx.com.pk/market-summary/` and overlays real live prices onto `/api/quotes`, `/api/market/overview`, `/api/stocks/{symbol}`, `/api/health`, and history bars. Commit: `f040c06`. Parser tested (HBL 305.5 ✓, MCB -0.62 ✓, KSE100 178100.92 ✓). All 6 regression tests PASSED.
- [ ] **(b) The watchlist keeps the stocks I add** — **PARTIAL / NOT DONE ON VERCEL RELOAD:** Code done on localhost; on Vercel, stocks disappear on reload because `DATABASE_URL` env var is not set → falls back to ephemeral `/tmp/professor_stocks.db`. Need persistent Postgres configured in Vercel project settings.
- [x] **(c) All chart timeframes work, including 1H and 4H** — **DONE:** `1D`–`1Y` use real daily bars. `5m/15m/1H/4H` subdivide daily OHLCV with `Simulated` badge (no real intraday API from PSX Lens).
