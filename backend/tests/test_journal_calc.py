import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from app.services.journal_calc import compute_trade, calc_qty

def test_t001():
    t = {"qty": 833, "entry_price": 100, "stop_loss": 94, "target": 118, "exit_price": 118, "charges": 600}
    r = compute_trade(500000, t)
    assert r["exposure"] == 83300
    assert r["risk_rs"] == 4998
    assert r["pnl"] == 14394
    assert round(r["return_pct"] * 100, 1) == 17.3
    assert r["rr"] == 3.0
    assert r["status"] == "CLOSED"

def test_t002():
    t = {"qty": 500, "entry_price": 200, "stop_loss": 190, "target": 230, "exit_price": 188, "charges": 500}
    r = compute_trade(500000, t)
    assert r["exposure"] == 100000
    assert r["risk_rs"] == 5000
    assert r["pnl"] == -6500
    assert round(r["return_pct"] * 100, 1) == -6.5
    assert r["rr"] == 3.0

def test_t003():
    t = {"qty": 333, "entry_price": 250, "stop_loss": 235, "target": 280, "current_price_manual": 262, "charges": 400}
    r = compute_trade(500000, t)
    assert r["exposure"] == 83250
    assert r["risk_rs"] == 4995
    assert r["pnl"] == 3596
    assert round(r["return_pct"] * 100, 1) == 4.3
    assert r["rr"] == 2.0
    assert r["status"] == "OPEN"

def test_summary():
    t1 = compute_trade(500000, {"qty": 833, "entry_price": 100, "stop_loss": 94, "target": 118, "exit_price": 118, "charges": 600})
    t2 = compute_trade(500000, {"qty": 500, "entry_price": 200, "stop_loss": 190, "target": 230, "exit_price": 188, "charges": 500})
    t3 = compute_trade(500000, {"qty": 333, "entry_price": 250, "stop_loss": 235, "target": 280, "current_price_manual": 262, "charges": 400})
    closed_pnl = t1["pnl"] + t2["pnl"]
    open_pnl = t3["pnl"]
    total = closed_pnl + open_pnl
    assert closed_pnl == 7894
    assert open_pnl == 3596
    assert total == 11490
    assert round(total / 500000 * 100, 2) == 2.30
    closed = [t for t in [t1, t2] if t["status"] == "CLOSED"]
    wins = [t for t in closed if t["pnl"] > 0]
    assert len(wins) / len(closed) == 0.5
    avg_win = sum(t["pnl"] for t in wins) / len(wins)
    avg_loss = sum(t["pnl"] for t in closed if t["pnl"] <= 0) / len([t for t in closed if t["pnl"] <= 0])
    assert avg_win == 14394
    assert avg_loss == -6500

def test_calc_qty_ok():
    r = calc_qty(500000, 1, None, 20, 18)
    assert r["qty"] == 2500
    assert r["exposure"] == 50000
    assert r["error"] == "OK"

def test_calc_qty_too_big():
    r = calc_qty(500000, 1, None, 1500, 1495)
    assert r["qty"] == 1000
    assert r["exposure"] == 1500000
    assert r["error"] == "TOO BIG: reduce Qty"

def test_calc_qty_bad_stop():
    r = calc_qty(500000, 1, None, 100, 100)
    assert r["error"] == "Stop loss must be below entry"

if __name__ == "__main__":
    test_t001(); test_t002(); test_t003(); test_summary()
    test_calc_qty_ok(); test_calc_qty_too_big(); test_calc_qty_bad_stop()
    print("ALL TESTS PASSED")