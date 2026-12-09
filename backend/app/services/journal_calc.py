from __future__ import annotations


def compute_trade(capital: float, trade: dict) -> dict:
    qty = trade.get("qty") or 0
    entry = trade.get("entry_price") or 0
    stop = trade.get("stop_loss") or 0
    target = trade.get("target")
    exit_price = trade.get("exit_price")
    current = trade.get("current_price_manual")
    charges = trade.get("charges") or 0

    exposure = qty * entry
    risk_rs = (entry - stop) * qty if entry and stop else 0
    risk_pct = risk_rs / capital if capital else 0

    if exit_price is not None:
        pnl = (exit_price - entry) * qty - charges
    elif current is not None:
        pnl = (current - entry) * qty - charges
    else:
        pnl = None

    return_pct = (pnl / exposure) if (pnl is not None and exposure) else None

    if target is not None and entry != stop and entry and stop:
        rr = (target - entry) / (entry - stop)
    else:
        rr = None

    if exit_price is None:
        status = "OPEN"
    else:
        status = "CLOSED"

    return {
        "status": status,
        "exposure": exposure,
        "risk_rs": risk_rs,
        "risk_pct": risk_pct,
        "pnl": pnl,
        "return_pct": return_pct,
        "rr": rr,
    }


def calc_qty(capital: float, risk_pct: float | None, risk_fixed: float | None, entry: float, stop: float) -> dict:
    if risk_fixed is not None and risk_fixed > 0:
        risk_rs = risk_fixed
    else:
        rp = risk_pct if risk_pct is not None else 0
        risk_rs = capital * (rp / 100.0) if rp else 0

    loss_per_share = entry - stop
    if loss_per_share <= 0:
        return {"error": "Stop loss must be below entry", "qty": 0, "exposure": 0, "real_risk": 0, "exposure_pct": 0, "ok": False}
    qty = int(risk_rs // loss_per_share)
    exposure = qty * entry
    real_risk = qty * loss_per_share
    exposure_pct = exposure / capital if capital else 0
    too_big = exposure > capital
    return {
        "error": "TOO BIG: reduce Qty" if too_big else "OK",
        "qty": qty,
        "exposure": exposure,
        "real_risk": real_risk,
        "exposure_pct": exposure_pct,
        "ok": not too_big,
    }