"""Paper position view, exactly matching the persisted simulated trade journal.

The live dashboard also consumes the verified TP diagnostic fields below.

No fabricated prices or PnL without a fresh quote. Uses marked price and the
same estimated 0.05% per-side taker fee as the existing paper settlement.
"""
import math
from symbol_config import ALLOWED_SYMBOLS, margin_asset

def view(trade,quotes,fee_rate=0.0005):
    if not trade:
        return None
    try:
        symbol=str(trade["symbol"])
        side=str(trade["side"])
        if side not in ("BUY","SELL") or symbol not in ALLOWED_SYMBOLS:
            return None
        entry=float(trade["entry"])
        qty=float(trade["qty"])
        stop=float(trade["stop"]) if trade.get("stop") is not None else None
        take_profit=float(trade["tp"]) if trade.get("tp") is not None else None
        if not all(math.isfinite(x) and x>0 for x in (entry,qty)):
            return None
        if stop is not None and (not math.isfinite(stop) or stop<=0):return None
        if take_profit is not None and (not math.isfinite(take_profit) or take_profit<=0):return None
        if stop is not None and take_profit is not None:
            if side=="BUY" and not(stop<entry<take_profit):return None
            if side=="SELL" and not(take_profit<entry<stop):return None
    except (TypeError,ValueError,KeyError,OverflowError):
        return None
    quote=(quotes.get("symbols") or {}).get(symbol) or {}
    live=not quote.get("stale",True) and quote.get("price") is not None
    price=quote.get("price") if live else None
    gross=net=None
    if price is not None:
        price=float(price)
        sign=1 if side=="BUY" else -1
        gross=(price-entry)*qty*sign
        net=gross-(entry+price)*qty*fee_rate
    entries=trade.get("entry_orders") or []
    entry_count=int(trade.get("entry_count") if trade.get("entry_count") is not None
                    else (len(entries) if entries else (0 if trade.get("external") else 1)))
    return {
        "symbol":symbol,"side":side,"quantity":qty,"marginAsset":margin_asset(symbol),
        "entryCount":entry_count,"entryLimit":3,
        "entryPrice":entry,"stopPrice":stop,"takeProfitPrice":take_profit,"exitMode":trade.get("exit_mode","AUTOMATIC"),
        # TP diagnostics are persisted by the live engine after the fee-aware
        # target is verified. Missing values stay null; never infer success.
        "takeProfitAlgoId":trade.get("tp_algo_id"),
        "takeProfitTracked":bool(trade.get("tp_algo_id")),
        "takeProfitMinNetProfitUSDC":trade.get("tp_min_net_profit_usdc"),
        "takeProfitMinNetProfitPct":trade.get("tp_min_net_profit_pct"),
        "takeProfitPositionNotionalUSDC":trade.get("tp_position_notional_usdc"),
        "takeProfitEstimatedNetProfitUSDC":trade.get("tp_estimated_net_profit_usdc"),
        "takeProfitFloorAdjusted":trade.get("tp_floor_adjusted"),
        "takeProfitStructureFallback":trade.get("tp_structure_fallback"),
        "takeProfitStructureFallbackReason":trade.get("tp_structure_fallback_reason"),
        "openAt":trade.get("at"),"isPaper":trade.get("paper",False),
        "markPrice":price,"markPriceStale":not live,
        "markAgeSeconds":quote.get("ageSeconds"),
        "estimatedGrossPnl":round(gross,4) if gross is not None else None,
        "estimatedNetPnl":round(net,4) if net is not None else None,
        "estimatedNetPnlPctNotional":round(net/(entry*qty)*100,3) if net is not None else None,
        "distanceToStopPct":round(abs(price-stop)/price*100,3) if price and stop is not None else None,
        "distanceToTakeProfitPct":round(abs(price-take_profit)/price*100,3) if price and take_profit is not None else None,
        "estimatedEntryNotional":round(entry*qty,4),
        "feeAssumption":"entry+exit 0.05% each, excludes funding, slippage, liquidation and price gaps",
    }
