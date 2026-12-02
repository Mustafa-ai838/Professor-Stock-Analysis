# Chart Drawing Tools Test Record

## Status

- Drawing toolbar and SVG drawing layer implemented for the chart page.
- Frontend production build: **PASS** (`npm run build`).
- Backend syntax check: **PASS** (`python -m py_compile` on changed backend files).
- Backend API tests: **BLOCKED** in the shared worktree. Importing the app fails because `backend/app/models/user_data.py` currently declares `StockNote` twice. That file belongs to concurrent work and was left untouched.
- Live Vercel verification: **PENDING** deployment.
- Touch drawing: **NOT SUPPORTED**; drawing stays desktop-only so chart touch gestures remain available.

## Behavior implemented

- Cursor, trend line, horizontal/vertical lines, rectangle, arrow, Fibonacci retracement, measure, text note, and eraser tools.
- Selection, point/whole-drawing dragging, color and thickness controls, Delete, Ctrl+Z, hide/show, and confirmed delete-all.
- Drawings and hidden state are stored in the database by user and symbol. Drawings from another timeframe are hidden with a notice rather than misplaced.
- Touch devices receive a desktop-only notice; no touch drawing is claimed.

## Live checks still required

- Verify each tool, selection/editing, erase, undo, hide/show, and confirmed delete-all on OGDC.
- Verify zoom/pan, timeframe hiding, reload persistence, and persistence from a second browser.
- Confirm saved data remains after the deployment.
