# Chart Drawing Tools Handoff

## Scope

The drawing toolbar is attached to `TradingViewChart` and implemented in isolated chart files. No market data or indicator calculations were changed. The chart right-side panel and `Market.tsx` were left untouched.

## Persistence

`ChartDrawingDocument` stores one JSON document per user and stock symbol. The `GET` and `PUT` endpoints are mounted under `/api/chart/drawings/{symbol}` and use the existing bearer-authenticated user lookup. The table is registered during app startup.

Drawings store their source timeframe and time/price points. The overlay converts those points through Lightweight Charts and hides drawings from other timeframes rather than guessing their placement.

## Interaction

The toolbar provides the ten requested tools, selection and dragging, color/width controls, undo, hide/show, and confirmed delete-all. The chart overlay resizes with the chart and does not change the chart's zoom or pan range. On coarse-pointer devices, drawing is disabled and the chart's touch gestures remain available.

## Validation and release

The frontend production build and Python syntax checks pass. The backend test module currently cannot import the app in the shared worktree because another uncommitted change declares `StockNote` twice in `backend/app/models/user_data.py`; that file was not modified. The live Vercel deployment and manual interaction checks remain pending.
