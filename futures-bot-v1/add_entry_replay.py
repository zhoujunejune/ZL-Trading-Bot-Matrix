"""Offline replay of the percentage-based BTCUSDC add-entry gate.

This module evaluates only add-entry eligibility and weighted-average transitions.
It does not simulate exits, fees, funding, liquidation, or strategy signal generation;
feed it timestamped historical prices and already-generated strategy directions.
"""
from __future__ import annotations


SECOND_ENTRY_DISTANCE_PCT = 6.5
THIRD_ENTRY_DISTANCE_PCT = 8.5
MAX_ENTRIES_PER_DIRECTION = 3


def replay_add_entry_gate(points, initial_price, side, initial_qty=1.0, default_add_qty=1.0):
    """Replay sorted or unsorted {timestamp, price, signal_side, qty?} observations."""
    side = str(side or "").upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    initial_price = float(initial_price)
    initial_qty = float(initial_qty)
    default_add_qty = float(default_add_qty)
    if min(initial_price, initial_qty, default_add_qty) <= 0:
        raise ValueError("initial price and quantities must be positive")

    fills = [{"timestamp": None, "price": initial_price, "qty": initial_qty, "entry": 1}]
    events = []
    latched = False
    max_adverse = 0.0
    distance_trigger_count = 0

    for point in sorted(points, key=lambda row: int(row.get("timestamp") or 0)):
        price = float(point.get("price") or 0)
        if price <= 0:
            continue
        count = len(fills)
        if count >= MAX_ENTRIES_PER_DIRECTION:
            break
        if count == 1:
            reference = fills[0]["price"]
            required_pct = SECOND_ENTRY_DISTANCE_PCT
        else:
            total_qty = sum(fill["qty"] for fill in fills)
            reference = sum(fill["price"] * fill["qty"] for fill in fills) / total_qty
            required_pct = THIRD_ENTRY_DISTANCE_PCT
        adverse = (reference - price) if side == "BUY" else (price - reference)
        adverse_pct = max(0.0, adverse / reference * 100.0)
        required_usdc = reference * required_pct / 100.0
        max_adverse = max(max_adverse, adverse)

        if not latched and adverse > 0 and adverse_pct > required_pct:
            latched = True
            distance_trigger_count += 1
            events.append({"event": "DISTANCE_TRIGGERED", "entry": count + 1,
                           "timestamp": point.get("timestamp"), "price": price,
                           "reference_price": reference, "distance_usdc": adverse,
                           "required_distance_usdc": required_usdc,
                           "distance_pct": adverse_pct,"required_distance_pct": required_pct})

        signal_side = str(point.get("signal_side") or "").upper()
        if latched and signal_side == side:
            qty = float(point.get("qty") or default_add_qty)
            if qty <= 0:
                continue
            fills.append({"timestamp": point.get("timestamp"), "price": price,
                          "qty": qty, "entry": count + 1})
            total_qty = sum(fill["qty"] for fill in fills)
            average = sum(fill["price"] * fill["qty"] for fill in fills) / total_qty
            events.append({"event": "FILLED", "entry": len(fills),
                           "timestamp": point.get("timestamp"), "price": price,
                           "qty": qty, "weighted_average": average})
            latched = False

    total_qty = sum(fill["qty"] for fill in fills)
    weighted_average = sum(fill["price"] * fill["qty"] for fill in fills) / total_qty
    return {
        "side": side,
        "entry_count": len(fills),
        "fills": fills,
        "events": events,
        "distance_trigger_count": distance_trigger_count,
        "weighted_average": weighted_average,
        "max_adverse_distance_usdc": max_adverse,
        "max_adverse_distance_pct": max((event.get("distance_pct",0) for event in events if event.get("event")=="DISTANCE_TRIGGERED"),default=0),
        "awaiting_signal": latched,
        "performance_pnl_available": False,
        "limitation": "仅回放补仓触发与成本变化；不代表完整策略收益回测",
    }
