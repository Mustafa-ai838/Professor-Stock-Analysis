# Professor Stock Analysis — Open Tasks

- [x] (a) Every stock in every list refreshes live — backend `/api/quotes` returns all 470 catalog stocks in 1 batched request, frontend refreshes every 60s when market is open and stops when closed, and displays `No data` if a quote is missing.
- [x] (b) The watchlist keeps the stocks I add — fixed in-flight GET cache invalidation, separated DB loads from quote refreshes, preserved failed DB writes visibly, prevented duplicate-add removal (verified locally; pending live site check).
- [ ] (c) All chart timeframes work, including 1H and 4H — verifying PSX Lens intraday capability and all UI timeframes (`5m`, `15m`, `1H`, `4H`, `1D`, `1W`, `1M`, `3M`, `1Y`) plus deploying and verifying all 3 tasks on `https://professor-stock-analysis.vercel.app`.
