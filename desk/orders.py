"""Levels and order tickets. Computed in code so no bot can invent a price.

Tickets are for you to review and enter at your broker. Nothing here submits an order.
"""
import math

STOP_ATR = 1.5       # stop distance in ATRs
MAX_RR = 3.0         # targets are capped at this multiple of risk
MIN_RR = 1.5         # below this reward:risk the desk waits, whatever Chief says
MAX_POSITION = 0.25  # cap on position size as a share of the account


def levels(snap: dict) -> dict:
    """Long-only v1. Entry at the last price, stop 1.5 ATR below.

    Target is the 20-day high when price is still under it; at new highs there is
    no overhead level, so the target is a 2R measured move. Capped at 3R either way.
    """
    entry = snap["last"]
    stop = round(entry - STOP_ATR * snap["atr14"], 2)
    risk = round(entry - stop, 2)
    target = snap["high20"] if snap["high20"] > entry else round(entry + 2 * risk, 2)
    target = min(target, round(entry + MAX_RR * risk, 2))  # a far-off high after a selloff is not a target
    return {
        "entry": entry,
        "stop": stop,
        "target": target,
        "risk_per_share": risk,
        "reward_risk": round((target - entry) / risk, 2) if risk > 0 else 0.0,
    }


def quantity(lv: dict, account: float, risk_pct: float) -> float:
    if lv["risk_per_share"] <= 0:
        return 0
    qty = min(account * risk_pct / 100 / lv["risk_per_share"], account * MAX_POSITION / lv["entry"])
    # whole shares for normal prices; fractional units when one unit costs more than the position cap
    return math.floor(qty) if qty >= 1 else round(qty, 4)


def ticket(snap: dict, lv: dict, qty: float, conviction: int, reason: str) -> dict:
    return {
        "symbol": snap["ticker"],
        "side": "BUY",
        "quantity": qty,
        "order_type": "LIMIT",
        "limit_price": lv["entry"],
        "stop_loss": lv["stop"],
        "take_profit": lv["target"],
        "time_in_force": "DAY",
        "notional": round(qty * lv["entry"], 2),
        "max_loss": round(qty * lv["risk_per_share"], 2),
        "reward_risk": lv["reward_risk"],
        "conviction": conviction,
        "reason": reason,
        "status": "NOT SUBMITTED - review and place it yourself",
    }
