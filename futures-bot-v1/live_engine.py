"""BTCUSDC real-order engine using BTCUSDC_USER_STRATEGY_V1.
Real orders remain disabled unless the owner switch is explicitly enabled.
Registers existing BTCUSDC account positions in the shared TP/add-entry ledger by design;
reconciles uncertain entries before any retry and never fabricates fills.
"""
import datetime as dt
from zoneinfo import ZoneInfo
import json
import math
import os
import pathlib
import re
import tempfile
import time
import traceback
import uuid
from decimal import Decimal, ROUND_DOWN, ROUND_CEILING, ROUND_FLOOR

import bot
import live_control
import live_settings
from controls import read_control
from position_view import view as position_view
from signal_audit import SignalAudit
from binance_trade_reconciliation import BinanceTradeReconciler


SYMBOLS=("BTCUSDC",)
# Owner-managed stop-loss mode: the bot never creates, edits or cancels any stop-loss.
# Bot-owned positions use one direction-level structural take-profit, refreshed after each add.
MANUAL_EXIT_MODE=True
TP_ONLY_MODE=True
from mtf_strategy import (signals as user_strategy_signals, add_signals as user_add_signals,
                          signal as user_strategy, diagnose as strategy_diagnose,
                          STRATEGY_VERSION, _closed_klines)
STATE_FILE=pathlib.Path(os.getenv("LIVE_STATE_FILE","/var/lib/zl-futures-bot/btcusdc-live-state.json"))
SIGNAL_AUDIT=SignalAudit()
MARKET_STREAM=None
HEDGE_MODE=False

def market_stream_status():
    return MARKET_STREAM.snapshot() if MARKET_STREAM else {"provider":"Binance USD-M WebSocket","connected":False,"fresh":False,"reason":"not_started"}

def clear_legacy_transient_cycle_halt(state=None):
    """Clear only legacy global latches created by transient live-cycle exceptions.

    An unresolved market-order intent is deliberately left untouched so it can
    be reconciled by the dedicated startup path. Positions and exchange orders
    are never modified here.
    """
    state=load() if state is None else state
    reason=str(state.get("halt_reason") or "")
    if not (state.get("halt") and reason.startswith("Live cycle failure:")
            and not state.get("pending")):
        return False
    state["halt"]=False
    state["halt_reason"]=None
    audit=list(state.get("halt_recovery_audit") or [])
    audit.append({
        "at":dt.datetime.now(dt.timezone.utc).isoformat(),
        "action":"clear_legacy_transient_cycle_failure_latch",
        "previousReason":reason,
        "pendingOrder":False,
        "positionsAndExchangeOrdersUntouched":True,
    })
    state["halt_recovery_audit"]=audit[-20:]
    persist(state)
    bot.log("futures_live_legacy_cycle_latch_cleared",previousReason=reason)
    return True

def record_cycle_error(state, exc):
    """Record a failed polling cycle without latching the worker or disabling live mode.

    A failed read/scan cycle means no new signal or order this round. The next
    scheduled cycle retries normally. Durable pending-order reconciliation and
    position/TP integrity checks retain their dedicated handling inside tick().
    """
    reason=type(exc).__name__+": "+str(exc)[:180]
    state["last_cycle_error"]={"reason":reason,"at":dt.datetime.now(dt.timezone.utc).isoformat()}
    scan=dict(state.get("last_scan") or {})
    scan.update({"status":"WAIT","reason":"本轮接口或运行异常，未产生新开仓/补仓订单；等待下一轮重试："+reason,
                 "updatedAt":int(time.time())})
    state["last_scan"]=scan
    persist(state)
    bot.log("futures_live_cycle_error_non_latching",errorClass=type(exc).__name__,
            error=str(exc)[:240],traceback=traceback.format_exc()[-3500:])
    return reason

def blank():
    return {"halt":False,"pending":None,"live_positions":{},"last_signals":{},"last_scan":{},
            "add_entry_eligibility":{},"add_entry_history":[],
            "day":None,"daily_stop_losses":0,"halt_reason":None,"history":[]}

def position_key(symbol, position_side):
    """One aggregated exchange position ledger per symbol and hedge direction."""
    return str(symbol)+":"+str(position_side or "BOTH")


MAX_ENTRIES_PER_DIRECTION=3
SECOND_ENTRY_DISTANCE_PCT=8.0
THIRD_ENTRY_DISTANCE_PCT=10.0
ADD_ENTRY_RULE_VERSION="ADVERSE_DISTANCE_PCT_8_10_V1"
SECOND_ENTRY_MARGIN_MULTIPLIER=1.10
THIRD_ENTRY_MARGIN_MULTIPLIER=1.20
ADD_ENTRY_MARGIN_RULE_VERSION="FIRST_ENTRY_MARGIN_BASE_100_110_120_V1"
MIN_NET_PROFIT_NOTIONAL_PCT=0.6
TP_POLICY_VERSION="BTCUSDC_TP_BALANCED_V2_0"
TP_STRUCTURE_LOOKBACK_15M=5
TP_REVIEW_FIRST_MS=30*60*1000
TP_REVIEW_SECOND_MS=60*60*1000
TP_EARLY_EXIT_MIN_NET_PROFIT_NOTIONAL_PCT=0.1
TP_REVIEW_RETRY_MS=60*1000
ADD_SIGNAL_MAX_AGE_MS=31*60*1000


def add_entry_signal_is_fresh(candidate, now_ms=None):
    """A 15m signal is valid only for its closed candle and a short handoff window."""
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    try:
        candle_open=int(candidate.get("candle_close") or 0)
    except (TypeError,ValueError,OverflowError):
        return False
    age=now_ms-candle_open
    try:
        timing_open=int(candidate.get("timing_candle_open") or 0)
    except (TypeError,ValueError,OverflowError):
        return False
    timing_age=now_ms-timing_open
    # The 15m setup and the latest closed 5m timing candle must both be fresh.
    return (candle_open>0 and 15*60*1000<=age<=ADD_SIGNAL_MAX_AGE_MS
            and timing_open>0 and 5*60*1000<=timing_age<=11*60*1000)


def record_add_entry_event(state, event, slot, trade=None, **details):
    """Append one deduplicated, durable add-entry state transition."""
    signal_key=details.get("signalKey")
    history=state.setdefault("add_entry_history",[])
    if signal_key and any(x.get("event")==event and x.get("slot")==slot
                          and x.get("signalKey")==signal_key for x in history[-30:]):
        return False
    row={"event":event,"slot":slot,"side":(trade or {}).get("side") or details.pop("side",None),
         "positionSide":(trade or {}).get("positionSide"),
         "entryCount":entry_count(trade) if trade else details.pop("entryCount",None),
         "at":int(time.time()),**details}
    history.append(row)
    state["add_entry_history"]=history[-100:]
    return True


def add_entry_volatility_reference(candles, price, now_ms=None):
    """Expose closed-1h ATR as context only; it never changes the fixed add gate."""
    closed,_=_closed_klines(candles,int(time.time()*1000) if now_ms is None else int(now_ms))
    if len(closed)<15 or not price or float(price)<=0:
        return {"available":False,"reason":"至少需要15根已收盘1小时K线"}
    true_ranges=[]
    previous=float(closed[-15][4])
    for row in closed[-14:]:
        high=float(row[2]);low=float(row[3]);close=float(row[4])
        true_ranges.append(max(high-low,abs(high-previous),abs(low-previous)))
        previous=close
    atr=sum(true_ranges)/len(true_ranges)
    current=float(price)
    return {"available":True,"timeframe":"1h","atrUSDC":round(atr,4),
            "atrPercent":round(atr/current*100,4),"distanceInATR":None,"referenceOnly":True}


def _entry_ledger(trade):
    """Return persisted bot entry intents/fills, migrating an existing single entry."""
    rows=trade.get("entry_orders")
    if isinstance(rows,list) and rows:
        return rows
    entry=float(trade.get("entry") or 0)
    qty=abs(float(trade.get("qty") or 0))
    if entry<=0 or qty<=0:
        return []
    # A pre-upgrade aggregate position is one historical entry for add-limit purposes.
    return [{"orderId":None,"clientOrderId":None,"qty":qty,"price":entry,
             "atMs":int(trade.get("opened_at_ms") or trade.get("at",0)*1000),
             "legacy":True}]


def entry_count(trade):
    return len(_entry_ledger(trade))


def first_entry_margin_usdc(trade, leverage=30.0):
    """Resolve the immutable first-entry margin base for one direction.

    New records use the exact requested margin budget. Legacy records are
    migrated from the first confirmed fill notional divided by its recorded
    leverage (or the current fixed leverage when older metadata is absent).
    """
    if not isinstance(trade,dict):
        return None
    for value in (trade.get("base_entry_margin_usdc"),trade.get("baseEntryMarginUSDC")):
        try:
            amount=float(value)
            if math.isfinite(amount) and amount>0:
                return amount
        except (TypeError,ValueError,OverflowError):
            pass
    rows=_entry_ledger(trade)
    if not rows:
        return None
    first=rows[0]
    for value in (first.get("marginUSDC"),first.get("margin_usdc")):
        try:
            amount=float(value)
            if math.isfinite(amount) and amount>0:
                return amount
        except (TypeError,ValueError,OverflowError):
            pass
    try:
        qty=abs(float(first.get("qty") or 0))
        price=float(first.get("price") or trade.get("entry") or 0)
        lev=float(first.get("leverage") or trade.get("entry_leverage") or leverage)
    except (TypeError,ValueError,OverflowError):
        return None
    if not all(math.isfinite(x) and x>0 for x in (qty,price,lev)):
        return None
    return qty*price/lev


def entry_margin_for_count(base_margin_usdc, existing_entries):
    """Margin budget for the next order; existing_entries is 0, 1, or 2."""
    try:
        base=float(base_margin_usdc)
        count=int(existing_entries)
    except (TypeError,ValueError,OverflowError):
        return None
    if not math.isfinite(base) or base<=0:
        return None
    multiplier={0:1.0,1:SECOND_ENTRY_MARGIN_MULTIPLIER,
                2:THIRD_ENTRY_MARGIN_MULTIPLIER}.get(count)
    return None if multiplier is None else base*multiplier


def add_entry_distance_requirement(entry_count, reference):
    """Return the configured adverse-distance percentage for the next entry."""
    pct=SECOND_ENTRY_DISTANCE_PCT if int(entry_count)==1 else THIRD_ENTRY_DISTANCE_PCT if int(entry_count)==2 else None
    if pct is None or reference is None or float(reference)<=0:
        return None,None
    reference_d=Decimal(str(reference))
    pct_d=Decimal(str(pct))
    return pct,float(reference_d*pct_d/Decimal("100"))


def add_entry_trigger(trade, side, price):
    """Latch eligibility only after adverse movement strictly exceeds its percentage."""
    rows=_entry_ledger(trade)
    count=len(rows)
    price=float(price or 0)
    if count==1:
        reference=float(rows[0].get("price") or trade.get("entry") or 0)
    elif count==2:
        # The exchange-reported entryPrice is the actual weighted average of both fills.
        reference=float(trade.get("entry") or 0)
    else:
        return None
    if price<=0 or reference<=0 or side not in ("BUY","SELL"):
        return None
    required_pct,required_usdc=add_entry_distance_requirement(count,reference)
    reference_d=Decimal(str(reference))
    price_d=Decimal(str(price))
    adverse=(reference_d-price_d) if side=="BUY" else (price_d-reference_d)
    if adverse<=0 or adverse*Decimal("100")<=reference_d*Decimal(str(required_pct)):
        return None
    distance=float(adverse)
    distance_pct=float(adverse*Decimal("100")/reference_d)
    return {"entryCount":count+1,"side":side,"triggerPrice":price,
            "referencePrice":reference,"distanceUSDC":distance,
            "requiredDistanceUSDC":required_usdc,"distancePct":distance_pct,
            "requiredDistancePct":required_pct,"ruleVersion":ADD_ENTRY_RULE_VERSION,
            "triggeredAt":int(time.time())}

def refresh_add_entry_eligibility(state, slot, trade, side, price):
    """Latch a crossed add threshold until that exact add is filled."""
    eligibility=state.setdefault("add_entry_eligibility",{})
    count=entry_count(trade)
    if count>=MAX_ENTRIES_PER_DIRECTION:
        return False
    expected=count+1
    current=eligibility.get(slot)
    if (isinstance(current,dict) and current.get("entryCount")==expected
            and current.get("side")==side):
        return False
    if current is not None:
        eligibility.pop(slot,None)
    trigger=add_entry_trigger(trade,side,price)
    if trigger is None:
        return False
    eligibility[slot]=trigger
    return True


def directional_add_eligibility(trade, side, price, activation=None):
    """Allow an add only after its adverse-distance threshold has been latched."""
    if trade is None:
        return True, "首笔入场", 0
    count=entry_count(trade)
    if count>=MAX_ENTRIES_PER_DIRECTION:
        return False, "该方向已达到3笔上限", count
    expected=count+1
    if (isinstance(activation,dict) and activation.get("entryCount")==expected
            and activation.get("side")==side):
        return True, f"第{expected}笔补仓资格已激活（触发价{float(activation.get('triggerPrice') or 0):.2f}）", count
    required=SECOND_ENTRY_DISTANCE_PCT if count==1 else THIRD_ENTRY_DISTANCE_PCT
    return False, f"等待第{expected}笔补仓资格激活：不利偏离需曾严格超过{required:.1f}%", count


def claim_signal_for_entry(state, slot, key, eligible):
    """Consume a candle signal only after its directional add gate passes."""
    if state["last_signals"].get(slot)==key or not eligible:
        return False
    state["last_signals"][slot]=key
    return True


def minimum_net_profit_floor_usdc(entry,quantity,info):
    """0.6% estimated net profit on entry notional, after both-side costs."""
    entry=float(entry)
    qty=float(_tp_quantity_text(quantity,info))
    if entry<=0 or qty<=0:
        raise ValueError("止盈净利润比例计算的入场价或数量无效")
    return qty*entry*(MIN_NET_PROFIT_NOTIONAL_PCT/100.0)


def estimate_structural_take_profit(side,entry,quantity,structure,info):
    """Keep the confirmed 15m structure unless estimated net is below 0.6%."""
    entry=float(entry);quantity=float(quantity);structure=float(structure)
    if entry<=0 or quantity<=0:
        raise RuntimeError("止盈估算的入场价或数量无效")
    if (side=="BUY" and structure<=entry) or (side=="SELL" and structure>=entry):
        raise RuntimeError("15分钟摆动结构位不在当前入场价的盈利方向")
    floor_usdc=minimum_net_profit_floor_usdc(entry,quantity,info)
    rounded_qty=float(_tp_quantity_text(quantity,info))
    notional=rounded_qty*entry
    floor_target=minimum_net_profit_target(side,entry,quantity,info,floor_usdc)
    target=max(structure,floor_target) if side=="BUY" else min(structure,floor_target)
    target=_tp_price_tick(target,side,info)
    estimated_net=estimate_tp_net_profit(side,entry,quantity,target,info)
    if target<=0 or (side=="BUY" and target<=entry) or (side=="SELL" and target>=entry):
        raise RuntimeError("重新计算的15分钟结构止盈不在有效盈利方向")
    if estimated_net+1e-9<floor_usdc:
        raise RuntimeError("按交易所数量精度和双边成本计算后，止盈目标仍无法达到0.6%名义价值净利润底线")
    return {"structure":structure,"target":target,
            "estimated_net_profit_usdc":round(estimated_net,8),
            "minimum_net_profit_usdc":round(floor_usdc,8),
            "minimum_net_profit_pct":MIN_NET_PROFIT_NOTIONAL_PCT,
            "position_notional_usdc":round(notional,8),
            "floor_adjusted":bool(target>structure if side=="BUY" else target<structure)}


def _structural_target_15m(rows,side,entry,lookback=TP_STRUCTURE_LOOKBACK_15M,now_ms=None):
    """Return the center confirmed pivot from the latest five closed 15m candles."""
    closed,_=_closed_klines(rows,int(time.time()*1000) if now_ms is None else int(now_ms))
    sample=closed[-int(lookback):]
    if len(sample)<5:
        return None
    highs=[float(x[2]) for x in sample]
    lows=[float(x[3]) for x in sample]
    entry=float(entry);middle=2
    if side=="BUY":
        level=highs[middle]
        return level if level>entry and level>=max(highs[:middle]) and level>max(highs[middle+1:]) else None
    if side=="SELL":
        level=lows[middle]
        return level if level<entry and level<=min(lows[:middle]) and level<min(lows[middle+1:]) else None
    return None


def _tp_structure_weakening(rows,side,now_ms=None):
    """Require two consecutive closed 15m closes through the preceding five-bar structure."""
    closed,_=_closed_klines(rows,int(time.time()*1000) if now_ms is None else int(now_ms))
    if len(closed)<7:
        return {"available":False,"weak":False,"reason":"结构确认至少需要7根已收盘15分钟K线"}
    reference=closed[-7:-2];confirm=closed[-2:]
    if side=="BUY":
        level=min(float(x[3]) for x in reference)
        closes=[float(x[4]) for x in confirm]
        weak=all(x<level for x in closes)
        label="两根15分钟收盘价均跌破前五根结构支撑"
    elif side=="SELL":
        level=max(float(x[2]) for x in reference)
        closes=[float(x[4]) for x in confirm]
        weak=all(x>level for x in closes)
        label="两根15分钟收盘价均突破前五根结构阻力"
    else:
        return {"available":False,"weak":False,"reason":"无效止盈方向"}
    return {"available":True,"weak":bool(weak),"level":level,
            "confirmCloses":closes,"confirmCloseTimes":[int(x[6]) for x in confirm],
            "reason":label if weak else "尚未连续两根收盘确认结构转弱"}


def early_profit_buffer_target(side,entry,quantity,mark,info):
    """Move TP just beyond mark only when estimated net clears the 0.1% buffer."""
    entry=float(entry);mark=float(mark)
    qty=float(_tp_quantity_text(quantity,info))
    notional=qty*entry
    buffer_usdc=notional*(TP_EARLY_EXIT_MIN_NET_PROFIT_NOTIONAL_PCT/100.0)
    current_net=estimate_tp_net_profit(side,entry,qty,mark,info)
    if current_net+1e-9<buffer_usdc:
        return None,{"available":False,"currentNetUSDC":round(current_net,8),
                     "requiredNetUSDC":round(buffer_usdc,8)}
    filters={x["filterType"]:x for x in info["filters"]}
    tick=float(Decimal(str(filters["PRICE_FILTER"]["tickSize"])))
    floor_target=minimum_net_profit_target(side,entry,qty,info,buffer_usdc)
    if side=="BUY":
        target=_tp_price_tick(max(floor_target,mark+tick),side,info)
    elif side=="SELL":
        target=_tp_price_tick(min(floor_target,mark-tick),side,info)
    else:
        raise ValueError("无效止盈方向")
    target_net=estimate_tp_net_profit(side,entry,qty,target,info)
    if ((side=="BUY" and target<=mark) or (side=="SELL" and target>=mark)
            or target_net+1e-9<buffer_usdc):
        raise RuntimeError("提前止盈目标未能同时满足触发方向和最低净利润缓冲")
    return target,{"available":True,"currentNetUSDC":round(current_net,8),
                   "requiredNetUSDC":round(buffer_usdc,8),
                   "targetNetUSDC":round(target_net,8),"target":target}


def structural_take_profit(api,trade,average_entry,info,preferred_structure=None,candles=None):
    """Use the latest five closed 15m bars and a 0.6% estimated net-profit floor."""
    entry=float(average_entry);qty=float(trade.get("qty") or 0)
    if entry<=0 or qty<=0:
        raise RuntimeError("止盈计算缺少交易所确认的持仓均价或数量")
    floor_usdc=minimum_net_profit_floor_usdc(entry,qty,info)
    rounded_qty=float(_tp_quantity_text(qty,info))
    position_notional=rounded_qty*entry
    structure=None;structure_lookup_error=None
    try:
        rows=candles if candles is not None else api.candles(trade["symbol"],"15m",50)
        structure=_structural_target_15m(rows,trade["side"],entry,lookback=TP_STRUCTURE_LOOKBACK_15M)
    except Exception as exc:
        structure_lookup_error=type(exc).__name__
        structure=None
    if structure is None:
        target=minimum_net_profit_target(trade["side"],entry,qty,info,floor_usdc)
        estimated_net=estimate_tp_net_profit(trade["side"],entry,qty,target,info)
        if estimated_net+1e-9<floor_usdc:
            raise RuntimeError("无有效15分钟结构位，且备用止盈无法满足0.6%名义价值净利润底线")
        trade["tp_min_net_profit_usdc"]=round(floor_usdc,8)
        trade["tp_min_net_profit_pct"]=MIN_NET_PROFIT_NOTIONAL_PCT
        trade["tp_position_notional_usdc"]=round(position_notional,8)
        trade["tp_estimated_net_profit_usdc"]=round(estimated_net,8)
        trade["tp_floor_adjusted"]=True
        trade["tp_structure_fallback"]="minimum_net_profit_floor"
        trade["tp_structure_fallback_reason"]=(
            "structure_lookup_error:"+structure_lookup_error
            if structure_lookup_error else "no_valid_confirmed_15m_pivot")
        return target,None
    estimate=estimate_structural_take_profit(trade["side"],entry,qty,structure,info)
    trade["tp_min_net_profit_usdc"]=estimate["minimum_net_profit_usdc"]
    trade["tp_min_net_profit_pct"]=estimate["minimum_net_profit_pct"]
    trade["tp_position_notional_usdc"]=estimate["position_notional_usdc"]
    trade["tp_estimated_net_profit_usdc"]=estimate["estimated_net_profit_usdc"]
    trade["tp_floor_adjusted"]=estimate["floor_adjusted"]
    trade.pop("tp_structure_fallback",None)
    trade.pop("tp_structure_fallback_reason",None)
    return estimate["target"],structure


def migrate_add_entry_eligibility(state):
    """Revalidate legacy latched USD thresholds against the new percentage rules."""
    eligibility=state.setdefault("add_entry_eligibility",{})
    positions=state.get("live_positions") or {}
    changed=False
    for slot,activation in list(eligibility.items()):
        trade=positions.get(slot)
        if not isinstance(activation,dict) or not isinstance(trade,dict):
            eligibility.pop(slot,None);changed=True;continue
        count=entry_count(trade)
        expected=count+1
        side=str(trade.get("side") or "").upper()
        if (count not in (1,2) or activation.get("entryCount")!=expected
                or activation.get("side")!=side):
            eligibility.pop(slot,None);changed=True;continue
        if activation.get("ruleVersion")==ADD_ENTRY_RULE_VERSION:
            continue
        try:
            reference=Decimal(str(activation.get("referencePrice")))
            distance=Decimal(str(activation.get("distanceUSDC")))
            required_pct=SECOND_ENTRY_DISTANCE_PCT if count==1 else THIRD_ENTRY_DISTANCE_PCT
            if reference<=0 or distance<=0 or distance*Decimal("100")<=reference*Decimal(str(required_pct)):
                raise ValueError("legacy add threshold does not meet new percentage")
            activation["distancePct"]=float(distance*Decimal("100")/reference)
            activation["requiredDistancePct"]=required_pct
            activation["requiredDistanceUSDC"]=float(reference*Decimal(str(required_pct))/Decimal("100"))
            activation["ruleVersion"]=ADD_ENTRY_RULE_VERSION
            changed=True
        except (TypeError,ValueError,ArithmeticError,OverflowError):
            eligibility.pop(slot,None);changed=True
    return changed


def load():
    if not STATE_FILE.exists():
        return blank()
    s=json.loads(STATE_FILE.read_text(encoding="utf-8"))
    if not isinstance(s,dict) or not isinstance(s.get("live_positions"),dict) or not isinstance(s.get("last_signals"),dict):
        raise RuntimeError("Live ledger schema mismatch; orders disabled")
    # Migrate the legacy symbol-only slot without discarding an existing trade.
    migrated={}
    for key,trade in s["live_positions"].items():
        if not isinstance(trade,dict) or not trade.get("symbol"):
            raise RuntimeError("Live position record invalid; orders disabled")
        side=trade.get("positionSide") or "BOTH"
        slot=position_key(trade["symbol"],side)
        if slot in migrated:
            raise RuntimeError("Duplicate live position direction in ledger; orders disabled")
        migrated[slot]=trade
    s["live_positions"]=migrated
    if "add_entry_eligibility" not in s:
        s["add_entry_eligibility"]={}
    if "add_entry_history" not in s:
        s["add_entry_history"]=[]
    legacy_tp_blocks=s.pop("tp_entry_blocks",{})
    if isinstance(legacy_tp_blocks,dict):
        for legacy_slot,legacy_issue in legacy_tp_blocks.items():
            legacy_trade=s["live_positions"].get(legacy_slot)
            if isinstance(legacy_trade,dict):
                legacy_reason=(legacy_issue.get("reason") if isinstance(legacy_issue,dict)
                               else str(legacy_issue))
                if legacy_reason:
                    legacy_trade.setdefault("tp_recovery_error",str(legacy_reason)[:220])
    if not isinstance(s.get("add_entry_history"),list):
        raise RuntimeError("Add-entry history ledger invalid; orders disabled")
    if not isinstance(s.get("add_entry_eligibility"),dict):
        raise RuntimeError("Add-entry eligibility ledger invalid; orders disabled")
    if migrate_add_entry_eligibility(s):
        persist(s)
    return s

def persist(state):
    STATE_FILE.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix=".live-state-",dir=str(STATE_FILE.parent))
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(state,f,ensure_ascii=False)
            f.flush();os.fsync(f.fileno())
        os.chmod(name,0o600);os.replace(name,STATE_FILE)
    finally:
        try:os.unlink(name)
        except FileNotFoundError:pass

def position_side(side,hedge):
    return ("LONG" if side=="BUY" else "SHORT") if hedge else "BOTH"

def adopt_exchange_positions(exchange_positions,state,hedge):
    """Adopt every existing exchange position into the shared entry/TP rule ledger."""
    adopted=[]
    for p in exchange_positions:
        if p.get("symbol") not in SYMBOLS:
            continue
        amount=float(p.get("positionAmt",0) or 0)
        if abs(amount)<=1e-10:
            continue
        side=str(p.get("positionSide","BOTH"))
        if hedge and side not in ("LONG","SHORT"):
            raise RuntimeError("Hedge-mode position has invalid positionSide; refusing entry")
        if not hedge:
            side="BOTH"
        direction=("BUY" if (side=="LONG" or (side=="BOTH" and amount>0)) else "SELL")
        slot=position_key(p["symbol"],side)
        if slot in state["live_positions"]:
            continue
        entry=float(p.get("entryPrice",0) or 0)
        qty=abs(amount)
        now_ms=int(time.time()*1000)
        trade={"symbol":p["symbol"],"side":direction,"positionSide":side,
               "qty":qty,"entry":entry,"at":int(time.time()),"opened_at_ms":now_ms,
               "paper":False,"external":False,"exit_mode":"TP_ONLY","algo_ids":[],
               "entry_orders":[{"orderId":None,"clientOrderId":None,"qty":qty,"price":entry,
                                "atMs":now_ms,"legacy":True}],
               "entry_count":1,"tp_algo_id":None,"tp":None}
        state["live_positions"][slot]=trade
        adopted.append({"symbol":p["symbol"],"positionSide":side,"qty":abs(amount)})
    if adopted:
        persist(state)
        bot.log("futures_external_positions_registered",positions=adopted)
    return adopted


def matching_position(exchange_positions,trade):
    return next((p for p in exchange_positions
        if p.get("symbol")==trade["symbol"] and
           p.get("positionSide","BOTH")==trade.get("positionSide","BOTH")
        and abs(float(p.get("positionAmt",0)))>0),None)

def should_latch_daily_loss_lock(is_stop_loss,daily_stop_losses):
    """Entry-only mode has no automated stop-loss counter lock."""
    if MANUAL_EXIT_MODE:
        return False
    return bool(is_stop_loss) and int(daily_stop_losses)>=10


def _finite_positive_float(value):
    try:
        parsed=float(value)
    except (TypeError,ValueError,OverflowError):
        return None
    return parsed if math.isfinite(parsed) and parsed>0 else None


def record_tp_management_issue(state,slot,trade,exc):
    """Record TP trouble without blocking entries or latching the engine."""
    reason=type(exc).__name__+": "+str(exc)[:180]
    trade["tp_exchange_verified"]=False
    trade["tp_recovery_error"]=reason
    trade["tp_issue_at"]=int(time.time())
    persist(state)
    bot.log("futures_tp_management_error_nonblocking",
            slot=slot,symbol=trade.get("symbol"),positionSide=trade.get("positionSide"),
            errorClass=type(exc).__name__,error=str(exc)[:220],
            engineHaltUnchanged=bool(state.get("halt")),entryGateUnchanged=True)
    return reason


def mark_tp_verified(state,slot,trade,algo_id=None):
    trade["tp_exchange_verified"]=True
    trade["tp_verified_at"]=int(time.time())
    trade.pop("tp_recovery_error",None)
    trade.pop("tp_issue_at",None)
    if algo_id is not None:
        trade["tp_algo_id"]=algo_id


def recover_stale_manual_exit_lock(state):
    """Clear only explicit legacy TP-caused halts; never touch the owner's live switch."""
    reason=str(state.get("halt_reason") or "")
    stale_tp_reason=(reason.startswith("TP-only order missing:")
        or reason.startswith("TP-only refresh failed")
        or reason.startswith("Staged profit management failed:"))
    positions=state.get("live_positions") or {}
    tp_only_positions=all(isinstance(t,dict) and t.get("exit_mode") in ("TP_ONLY","MANUAL")
                          for t in positions.values())
    if not (state.get("halt") and stale_tp_reason and tp_only_positions and not state.get("pending")):
        return False
    previous=reason
    state["halt"]=False
    state["halt_reason"]=None
    audit=list(state.get("halt_recovery_audit") or [])
    audit.append({"at":dt.datetime.now(dt.timezone.utc).isoformat(),
        "action":"clear_legacy_tp_global_latch_without_entry_lock",
        "previousReason":previous,"preservedPositionSlots":sorted(positions.keys()),
        "exchangeOrdersUntouched":True,"ownerLiveSwitchUnchanged":True})
    state["halt_recovery_audit"]=audit[-20:]
    persist(state)
    bot.log("legacy_tp_global_latch_cleared_nonblocking",
            previousReason=previous,preservedPositionSlots=sorted(positions.keys()),
            ownerLiveSwitchUnchanged=True)
    return True


def halt(state,reason):
    state["halt"]=True
    state["halt_reason"]=str(reason)[:180]
    persist(state)
    live_control.save_enabled(False)
    bot.log("futures_live_halted",reason=state["halt_reason"])

def flatten(api,exchange_position,hedge):
    sym=exchange_position["symbol"]
    amt=abs(float(exchange_position["positionAmt"]))
    if not amt:return
    side="SELL" if (float(exchange_position["positionAmt"])>0 or exchange_position.get("positionSide")=="LONG") else "BUY"
    params={"symbol":sym,"side":side,"type":"MARKET","quantity":str(amt),
            "newClientOrderId":"ZLE_"+uuid.uuid4().hex[:22]}
    if hedge:params["positionSide"]=exchange_position["positionSide"]
    else:params["reduceOnly"]="true"
    api.call("POST","/fapi/v1/order",params,signed=True)
    bot.log("futures_emergency_close_sent",symbol=sym)

def _matching_open_take_profit(api,trade):
    """Return only active bot-owned TP orders matching this symbol/hedge slot.

    Ownership is established by the persisted algoId or the bot's immutable
    clientAlgoId namespace. Direction/type alone is never sufficient: manual
    take-profit and all stop orders must remain untouched.
    """
    expected_side="SELL" if trade["side"]=="BUY" else "BUY"
    expected_position=trade.get("positionSide","BOTH")
    tracked_id=str(trade.get("tp_algo_id") or "")
    matches=[]
    for order in api.algo_open(trade["symbol"]):
        if not isinstance(order,dict):
            continue
        order_type=str(order.get("orderType") or order.get("type") or "").upper()
        client_id=str(order.get("clientAlgoId") or "")
        algo_id=str(order.get("algoId") or "")
        bot_owned=(bool(tracked_id) and algo_id==tracked_id) or client_id.startswith(("ZLTP_","ZLT_"))
        close_position=str(order.get("closePosition",False)).lower()=="true"
        quantity_value=order.get("quantity")
        if quantity_value in (None,""):
            quantity_value=order.get("origQty")
        quantity_ok=close_position or _finite_positive_float(quantity_value) is not None
        order_status=str(order.get("algoStatus") or order.get("status") or "NEW").upper()
        if (bot_owned
                and order.get("symbol")==trade["symbol"]
                and order.get("side")==expected_side
                and str(order.get("positionSide","BOTH"))==str(expected_position)
                and order_type=="TAKE_PROFIT_MARKET"
                and quantity_ok
                and order_status in ("NEW","WORKING")):
            matches.append(order)
    return matches



def _tp_quantity_text(quantity,info):
    filters={x["filterType"]:x for x in info["filters"]}
    lot=filters.get("MARKET_LOT_SIZE") or filters.get("LOT_SIZE")
    if not lot:
        raise RuntimeError("TP quantity filter is unavailable")
    step=Decimal(str(lot["stepSize"]))
    qty=(Decimal(str(quantity))/step).to_integral_value(rounding=ROUND_DOWN)*step
    if qty<=0 or qty<Decimal(str(lot["minQty"])):
        raise RuntimeError("TP close quantity is below the exchange minimum")
    return format(qty,"f")


def _tp_price_tick(price,side,info):
    filters={x["filterType"]:x for x in info["filters"]}
    tick=Decimal(str(filters["PRICE_FILTER"]["tickSize"]))
    rounding=ROUND_CEILING if side=="BUY" else ROUND_FLOOR
    rounded=(Decimal(str(price))/tick).to_integral_value(rounding=rounding)*tick
    if rounded<=0:
        raise RuntimeError("止盈价格精度换算后无效")
    return float(rounded)


def estimate_tp_net_profit(side,entry,quantity,target,info):
    """Estimated TP net after both-side taker fees and configured slippage allowance."""
    qty=float(_tp_quantity_text(quantity,info))
    rate=float(bot.TAKER_FEE)+float(bot.PAPER_SLIPPAGE)
    if qty<=0 or entry<=0 or target<=0 or rate<0 or rate>=1:
        raise ValueError("止盈净利润估算参数无效")
    if side=="BUY":
        gross=qty*(target-entry)
    elif side=="SELL":
        gross=qty*(entry-target)
    else:
        raise ValueError("无效止盈方向")
    estimated_cost=qty*rate*(entry+target)
    return gross-estimated_cost


def minimum_net_profit_target(side,entry,quantity,info,min_net_profit=None):
    """Solve the trigger price needed for the requested estimated net USDC profit."""
    qty=float(_tp_quantity_text(quantity,info))
    entry=float(entry)
    if min_net_profit is None:
        min_net_profit=minimum_net_profit_floor_usdc(entry,qty,info)
    floor=float(min_net_profit)
    rate=float(bot.TAKER_FEE)+float(bot.PAPER_SLIPPAGE)
    if qty<=0 or entry<=0 or floor<=0 or rate<0 or rate>=1:
        raise ValueError("止盈净利润下限参数无效")
    if side=="BUY":
        raw=(floor/qty+(1+rate)*entry)/(1-rate)
    elif side=="SELL":
        raw=((1-rate)*entry-floor/qty)/(1+rate)
    else:
        raise ValueError("无效止盈方向")
    if raw<=0:
        raise RuntimeError("当前仓位数量不足以计算有效的净利润止盈价")
    target=_tp_price_tick(raw,side,info)
    # Verify after exchange tick rounding; move one tick outward if necessary.
    tick=Decimal(str({x["filterType"]:x for x in info["filters"]}["PRICE_FILTER"]["tickSize"]))
    for _ in range(3):
        if estimate_tp_net_profit(side,entry,qty,target,info)+1e-9>=floor:
            return target
        target=float(Decimal(str(target))+tick if side=="BUY" else Decimal(str(target))-tick)
        if target<=0:
            break
    raise RuntimeError("价格精度换算后无法满足止盈净利润下限")


def _submit_tp(api,trade,info,hedge,target):
    if not hedge:
        raise RuntimeError("Quantity-based take-profit requires Hedge Mode")
    qty=float(trade.get("qty") or 0)
    if qty<=0:
        raise RuntimeError("TP close quantity is invalid")
    params={"algoType":"CONDITIONAL","symbol":trade["symbol"],
        "side":"SELL" if trade["side"]=="BUY" else "BUY","type":"TAKE_PROFIT_MARKET",
        "quantity":_tp_quantity_text(qty,info),
        "triggerPrice":bot.price_tick(float(target),info),"workingType":"MARK_PRICE",
        "clientAlgoId":"ZLTP_"+uuid.uuid4().hex[:22]}
    # Hedge Mode + positionSide confines the close to this direction.
    # No closePosition or reduceOnly flag: owner-managed closePosition stops remain untouched.
    params["positionSide"]=trade["positionSide"]
    result=api.call("POST","/fapi/v1/algoOrder",params,signed=True)
    aid=result.get("algoId")
    if not aid:raise RuntimeError("TP-only response has no algoId")
    return aid


def _tp_present(api,trade,algo_id):
    return any(str(x.get("algoId"))==str(algo_id) for x in _matching_open_take_profit(api,trade))


def _wait_tp_present(api,trade,algo_id,expected=True,attempts=5):
    for attempt in range(max(1,int(attempts))):
        if _tp_present(api,trade,algo_id)==bool(expected):
            return True
        if attempt+1<attempts:time.sleep(0.2)
    return False


def install_tp_only(api,trade,info,hedge):
    if not hedge:
        raise RuntimeError("Quantity-based take-profit requires Hedge Mode")
    existing=_matching_open_take_profit(api,trade)
    if existing and len(existing)!=1:
        raise RuntimeError("同方向存在多个止盈单，无法唯一识别，拒绝自动接管")
    entry_for_floor=_finite_positive_float(trade.get("entry")) or 0.0
    qty_for_floor=_finite_positive_float(trade.get("qty")) or 0.0
    floor_usdc=minimum_net_profit_floor_usdc(entry_for_floor,qty_for_floor,info)
    position_notional_usdc=float(_tp_quantity_text(qty_for_floor,info))*entry_for_floor
    if existing:
        current=existing[0]
        aid=current.get("algoId")
        old_target=_finite_positive_float(current.get("triggerPrice")) or 0.0
        entry=_finite_positive_float(trade.get("entry")) or 0.0
        qty=_finite_positive_float(trade.get("qty")) or 0.0
        if not aid or old_target<=0 or entry<=0 or qty<=0:
            raise RuntimeError("Existing take-profit or exchange position is incomplete")
        if (trade["side"]=="BUY" and old_target<=entry) or (trade["side"]=="SELL" and old_target>=entry):
            raise RuntimeError("Existing take-profit is on the wrong side of the position entry")
        existing_net=estimate_tp_net_profit(trade["side"],entry,qty,old_target,info)
        existing_qty=current.get("quantity")
        if existing_qty in (None,""):
            existing_qty=current.get("origQty")
        close_position=str(current.get("closePosition",False)).lower()=="true"
        quantity_mismatch=False
        if not close_position:
            parsed_existing_qty=_finite_positive_float(existing_qty)
            if parsed_existing_qty is None:
                raise RuntimeError("Existing bot TP quantity is missing or invalid; refusing to assume protection")
            quantity_mismatch=(Decimal(str(parsed_existing_qty))!=Decimal(_tp_quantity_text(qty,info)))
        needs_floor_refresh=existing_net+1e-9<floor_usdc
        if needs_floor_refresh or quantity_mismatch:
            replacement_target=(minimum_net_profit_target(
                trade["side"],entry,qty,info,floor_usdc)
                if needs_floor_refresh else old_target)
            # Only the bot-owned TP returned by _matching_open_take_profit can
            # be replaced here. Manual TP/SL orders are never adopted or cancelled.
            aid=refresh_tp_only(api,trade,info,hedge,replacement_target)
            trade["tp_min_net_profit_usdc"]=floor_usdc
            trade["tp_estimated_net_profit_usdc"]=round(
                estimate_tp_net_profit(trade["side"],entry,qty,replacement_target,info),8)
            trade["tp_floor_adjusted"]=needs_floor_refresh
        else:
            aid=current.get("algoId")
            trade["tp"]=old_target
            trade["tp_reused_existing"]=True
            trade["tp_existing_client_algo_id"]=current.get("clientAlgoId")
            trade["tp_min_net_profit_usdc"]=floor_usdc
            trade["tp_estimated_net_profit_usdc"]=round(existing_net,8)
            trade["tp_floor_adjusted"]=False
    else:
        entry=_finite_positive_float(trade.get("entry")) or 0.0
        qty=_finite_positive_float(trade.get("qty")) or 0.0
        target=_finite_positive_float(trade.get("tp"))
        if target is None:
            target,structure=structural_take_profit(
                api,trade,entry,info,
                preferred_structure=trade.get("target_structure"))
            trade["target_structure"]=structure
            trade["tp"]=target
        if target<=0 or entry<=0 or qty<=0:
            raise RuntimeError("TP target or exchange position is invalid")
        if (trade["side"]=="BUY" and target<=entry) or (trade["side"]=="SELL" and target>=entry):
            raise RuntimeError("TP target invalid relative to fill")
        estimated_net=estimate_tp_net_profit(trade["side"],entry,qty,target,info)
        floor_adjusted=estimated_net+1e-9<floor_usdc
        if floor_adjusted:
            target=minimum_net_profit_target(
                trade["side"],entry,qty,info,floor_usdc)
            estimated_net=estimate_tp_net_profit(trade["side"],entry,qty,target,info)
        if estimated_net+1e-9<floor_usdc:
            raise RuntimeError("新仓止盈未达到0.6%名义价值预计净利润底线，拒绝提交")
        target=_tp_price_tick(target,trade["side"],info)
        trade["tp"]=target
        trade["tp_min_net_profit_usdc"]=floor_usdc
        trade["tp_estimated_net_profit_usdc"]=round(
            estimate_tp_net_profit(trade["side"],entry,qty,target,info),8)
        trade["tp_floor_adjusted"]=floor_adjusted
        try:
            aid=_submit_tp(api,trade,info,hedge,target)
            if not _wait_tp_present(api,trade,aid,True):
                raise RuntimeError("新数量型止盈提交后未能在交易所活动订单中核实")
        except Exception as exc:
            if _binance_error_code(exc)!=-4130:
                raise
            fallback=_matching_open_take_profit(api,trade)
            if len(fallback)!=1:
                raise RuntimeError("Binance拒绝新止盈，且无法唯一识别该方向现有止盈单") from exc
            aid=fallback[0].get("algoId")
            old_target=float(fallback[0].get("triggerPrice") or 0)
            if not aid or old_target<=0:
                raise RuntimeError("Binance拒绝新止盈，机器人旧止盈信息不完整") from exc
            fallback_net=estimate_tp_net_profit(trade["side"],entry,qty,old_target,info)
            if fallback_net+1e-9<floor_usdc:
                raise RuntimeError("Binance拒绝新止盈，现有机器人止盈也未满足0.6%名义价值净利润底线") from exc
            trade["tp"]=old_target
            trade["tp_reused_existing"]=True
            trade["tp_existing_client_algo_id"]=fallback[0].get("clientAlgoId")
            trade["tp_estimated_net_profit_usdc"]=round(fallback_net,8)
    trade["tp_min_net_profit_usdc"]=round(floor_usdc,8)
    trade["tp_min_net_profit_pct"]=MIN_NET_PROFIT_NOTIONAL_PCT
    trade["tp_position_notional_usdc"]=round(position_notional_usdc,8)
    trade["algo_ids"]=[aid];trade["tp_algo_id"]=aid;trade["exit_mode"]="TP_ONLY"
    return aid


def refresh_tp_only(api,trade,info,hedge,new_target):
    """Stage and verify the new quantity TP before cancelling the prior bot TP.

    The new order is scoped to this hedge direction and exact exchange position
    quantity. Manual stop-loss and manual take-profit orders are never cancelled.
    """
    matches=_matching_open_take_profit(api,trade)
    tracked=str(trade.get("tp_algo_id") or "")
    # TP management is delegated for every position; stop-loss orders are not selected here.
    owned=list(matches)
    if len(owned)>1:
        raise RuntimeError("同方向存在多个止盈单，拒绝自动清理以免误取消")
    old=owned[0] if owned else None
    old_id=old.get("algoId") if old else None
    old_target=float(old.get("triggerPrice") or 0) if old else None
    old_cancelled=False
    if old and (not old_id or not old_target):
        raise RuntimeError("机器人旧止盈缺少可恢复的订单ID或触发价；拒绝自动替换")
    new_target=float(new_target)
    try:
        new_id=_submit_tp(api,trade,info,hedge,new_target)
    except Exception as submit_exc:
        if _binance_error_code(submit_exc)!=-4130 or not old:
            # A regular submit failure keeps the old TP active and untouched.
            raise
        # Binance rejected the staged order because this hedge slot already owns
        # a closePosition TP. Only on this precise response, replace that one
        # bot-owned TP with an immediate restore path if the new order fails.
        cancel_error=None
        try:
            api.call("DELETE","/fapi/v1/algoOrder",
                     {"symbol":trade["symbol"],"algoId":old_id},signed=True)
        except Exception as exc:
            cancel_error=exc
        if not _wait_tp_present(api,trade,old_id,False):
            bot.log("futures_tp_refresh_4130_old_cancel_unconfirmed",
                    symbol=trade["symbol"],positionSide=trade.get("positionSide","BOTH"),
                    oldAlgoId=old_id,cancelErrorClass=type(cancel_error).__name__ if cancel_error else None)
            raise RuntimeError("币安拒绝先挂新止盈，旧机器人止盈撤销状态未确认；保留原单并停止新增开仓") from submit_exc
        old_cancelled=True
        try:
            new_id=_submit_tp(api,trade,info,hedge,new_target)
            if not _wait_tp_present(api,trade,new_id,True):
                raise RuntimeError("替换后的新数量止盈未能核实")
        except Exception as replace_exc:
            try:
                restored_id=_submit_tp(api,trade,info,hedge,old_target)
                if not _wait_tp_present(api,trade,restored_id,True):
                    raise RuntimeError("旧止盈恢复后未能在交易所确认")
                trade["tp"]=old_target;trade["tp_algo_id"]=restored_id
                trade["algo_ids"]=[restored_id];trade["exit_mode"]="TP_ONLY"
                bot.log("futures_tp_refresh_4130_old_target_restored",
                        symbol=trade["symbol"],positionSide=trade.get("positionSide","BOTH"),
                        oldAlgoId=old_id,restoredAlgoId=restored_id,
                        failedNewTarget=new_target,errorClass=type(replace_exc).__name__)
            except Exception as restore_exc:
                trade["tp_replace_recovery_pending"]={
                    "oldAlgoId":old_id,"oldTarget":old_target,"newTarget":new_target,
                    "at":int(time.time()),"reason":type(restore_exc).__name__}
                trade["tp_algo_id"]=None;trade["algo_ids"]=[]
                bot.log("futures_tp_refresh_4130_restore_failed",
                        symbol=trade["symbol"],positionSide=trade.get("positionSide","BOTH"),
                        oldAlgoId=old_id,errorClass=type(restore_exc).__name__)
                raise RuntimeError("新止盈创建失败，且旧止盈恢复也未确认；已不不改变开仓资格，必须人工核查") from restore_exc
            raise RuntimeError("币安-4130阻止先挂新单；已恢复旧止盈目标并不不改变开仓资格") from replace_exc
    if not _wait_tp_present(api,trade,new_id,True):
        # The old TP remains intact; never cancel it while the new order is unconfirmed.
        raise RuntimeError("新止盈未能确认有效；旧止盈保持不动")
    if old and not old_cancelled and str(old_id)!=str(new_id):
        cancel_error=None
        try:
            api.call("DELETE","/fapi/v1/algoOrder",{"symbol":trade["symbol"],"algoId":old_id},signed=True)
        except Exception as exc:
            cancel_error=exc
        if not _wait_tp_present(api,trade,old_id,False):
            trade["tp"]=new_target
            trade["tp_algo_id"]=new_id
            trade["algo_ids"]=[new_id,old_id]
            trade["exit_mode"]="TP_ONLY"
            bot.log("futures_tp_refresh_old_order_cancel_unconfirmed",
                    symbol=trade["symbol"],positionSide=trade.get("positionSide","BOTH"),
                    oldAlgoId=old_id,newAlgoId=new_id,
                    cancelErrorClass=type(cancel_error).__name__ if cancel_error else None)
            raise RuntimeError("新止盈已确认，但旧止盈撤销未确认；已保留新单并不不改变开仓资格；记录异常并重试")
    trade["tp"]=new_target;trade["tp_algo_id"]=new_id
    trade["algo_ids"]=[new_id];trade["exit_mode"]="TP_ONLY"
    trade.pop("tp_reused_existing",None);trade.pop("tp_existing_client_algo_id",None)
    trade.pop("tp_replace_recovery_pending",None)
    return new_id

def _position_opened_at_ms(trade):
    """Use earliest confirmed entry timestamp; adds never reset position age."""
    value=_finite_positive_float(trade.get("opened_at_ms"))
    if value is not None:
        trade["opened_at_ms"]=int(value)
        return int(value)
    stamps=[]
    for row in _entry_ledger(trade):
        stamp=_finite_positive_float(row.get("atMs"))
        if stamp is None:
            stamp=_finite_positive_float(row.get("at"))
            if stamp is not None:
                stamp*=1000
        if stamp is not None:
            stamps.append(int(stamp))
    if not stamps:
        stamp=_finite_positive_float(trade.get("at"))
        stamps=[int(stamp*1000)] if stamp is not None else [int(time.time()*1000)]
    trade["opened_at_ms"]=min(stamps)
    return trade["opened_at_ms"]


def _tp_review_stage(trade,age_ms,last_closed_15m_ms):
    if age_ms<TP_REVIEW_FIRST_MS:
        return None
    if not trade.get("tp_review_30m_done"):
        return "30m"
    if age_ms<TP_REVIEW_SECOND_MS:
        return None
    if not trade.get("tp_review_60m_done"):
        return "60m"
    if int(last_closed_15m_ms or 0)>int(trade.get("tp_last_reviewed_15m_close_ms") or 0):
        return "15m"
    return None


def manage_dynamic_take_profit(api,state,symbol,info,candles,hedge,now_ms=None):
    """Balanced V2.0 reviews at 30m, 60m, then each new 15m close."""
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    closed,_=_closed_klines(candles,now_ms)
    if not closed:
        return
    last_close_ms=int(closed[-1][6])
    for slot,trade in list((state.get("live_positions") or {}).items()):
        if trade.get("symbol")!=symbol or trade.get("exit_mode") not in ("TP_ONLY","MANUAL"):
            continue
        try:
            opened_at=_position_opened_at_ms(trade)
            age_ms=max(0,now_ms-opened_at)
            stage=_tp_review_stage(trade,age_ms,last_close_ms)
            if stage is None or now_ms<int(trade.get("tp_review_retry_after_ms") or 0):
                continue
            weakening=_tp_structure_weakening(candles,trade["side"],now_ms)
            target,structure=structural_take_profit(
                api,trade,float(trade.get("entry") or 0),info,candles=candles)
            target_source="15m_structure_or_0.6pct_floor"
            early_detail=None
            if age_ms>=TP_REVIEW_SECOND_MS and weakening.get("available") and weakening.get("weak"):
                mark=float(api.mark(symbol))
                early_target,early_detail=early_profit_buffer_target(
                    trade["side"],float(trade.get("entry") or 0),
                    float(trade.get("qty") or 0),mark,info)
                if early_target is not None:
                    target=early_target
                    target_source="two_close_weakness_positive_net_buffer"
            target=_tp_price_tick(target,trade["side"],info)
            matches=_matching_open_take_profit(api,trade)
            if len(matches)>1:
                raise RuntimeError("同方向存在多个机器人止盈单，无法安全更新")
            if matches:
                old_target=_finite_positive_float(matches[0].get("triggerPrice"))
                if old_target is None or abs(old_target-target)>1e-9:
                    aid=refresh_tp_only(api,trade,info,hedge,target)
                else:
                    aid=matches[0].get("algoId")
                    trade["tp"]=old_target
            else:
                trade["tp"]=target
                aid=install_tp_only(api,trade,info,hedge)
            trade["tp"]=target if not trade.get("tp_reused_existing") else trade.get("tp")
            trade["target_structure"]=structure
            if stage=="30m":
                trade["tp_review_30m_done"]=True
            elif stage=="60m":
                trade["tp_review_60m_done"]=True
                trade["tp_last_reviewed_15m_close_ms"]=last_close_ms
            else:
                trade["tp_last_reviewed_15m_close_ms"]=last_close_ms
            trade["tp_review_last_stage"]=stage
            trade["tp_reviewed_at_ms"]=now_ms
            trade["tp_review_retry_after_ms"]=0
            mark_tp_verified(state,slot,trade,aid)
            persist(state)
            bot.log("futures_tp_v2_review_completed",symbol=symbol,
                positionSide=trade.get("positionSide"),stage=stage,
                ageMinutes=round(age_ms/60000,2),target=trade.get("tp"),
                targetSource=target_source,structure=structure,
                minimumNetProfitPct=MIN_NET_PROFIT_NOTIONAL_PCT,
                weakness=weakening.get("weak",False),earlyProfitBuffer=early_detail)
        except Exception as exc:
            trade["tp_review_retry_after_ms"]=now_ms+TP_REVIEW_RETRY_MS
            record_tp_management_issue(state,slot,trade,exc)


def reconcile(api,state,hedge,exchange_positions=None):
    actual=api.positions() if exchange_positions is None else exchange_positions
    owned=state["live_positions"]
    for slot,trade in list(owned.items()):
        sym=trade["symbol"]
        p=matching_position(actual,trade)
        if not p:
            # Do not erase the local record while exchange-side order status is unknown.
            try:
                open_algos=api.algo_open(sym)
                current_ids={str(x.get("algoId")) for x in open_algos if isinstance(x,dict)}
                for aid in trade.get("algo_ids",[]):
                    if str(aid) in current_ids:
                        api.call("DELETE","/fapi/v1/algoOrder",
                                 {"symbol":sym,"algoId":aid},signed=True)
            except Exception as exc:
                record_tp_management_issue(state,slot,trade,exc)
                continue
            if MANUAL_EXIT_MODE:
                net=0.0
            else:
                rows=api.call("GET","/fapi/v1/income",{
                    "symbol":sym,"startTime":max(0,int(trade.get("opened_at_ms",trade["at"]*1000))),
                    "endTime":int(time.time()*1000),"limit":1000},signed=True)
                net=sum(float(x.get("income",0)) for x in rows
                        if x.get("incomeType") in ("REALIZED_PNL","COMMISSION"))
                if not rows:
                    halt(state,"Closed position PnL unavailable; manual review required")
                    raise RuntimeError("Cannot verify realized PnL after exchange close")
            today=dt.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
            if state.get("day")!=today:
                state["day"]=today
                state["daily_stop_losses"]=0
            is_stop_loss=(net<0) and not MANUAL_EXIT_MODE
            if not MANUAL_EXIT_MODE:
                if is_stop_loss:
                    state["daily_stop_losses"]=int(state.get("daily_stop_losses",0))+1
                else:
                    state["daily_stop_losses"]=0
            state["history"].append({"symbol":sym,"side":trade["side"],
                     "entry":trade["entry"],"exit":None,"net":net,
                     "reason":"MANUAL_EXIT" if MANUAL_EXIT_MODE else ("STOP_LOSS" if is_stop_loss else "EXCHANGE_POSITION_CLOSED"),
                     "at":int(time.time())})
            state["history"]=state["history"][-300:]
            del owned[slot]
            state.setdefault("add_entry_eligibility",{}).pop(slot,None)
            if should_latch_daily_loss_lock(is_stop_loss,state["daily_stop_losses"]):
                state["halt"]=True
                state["halt_reason"]="daily_ten_consecutive_losses"
                live_control.save_enabled(False)
            persist(state)
            bot.log("futures_exchange_position_closed",symbol=sym,positionSide=trade.get("positionSide","BOTH"))
            continue
        if trade.get("exit_mode") in ("TP_ONLY","MANUAL"):
            trade["external"]=False
            trade["exit_mode"]="TP_ONLY"
            trade["qty"]=abs(float(p.get("positionAmt") or 0))
            trade["entry"]=float(p.get("entryPrice") or trade.get("entry") or 0)
            trade["entry_orders"]=_entry_ledger(trade)
            trade["entry_count"]=len(trade["entry_orders"])
            trade["tp_exchange_verified"]=False
            try:
                market_info=api.info().get(sym)
                if not market_info:
                    raise RuntimeError("Market filters unavailable for TP")
                # Existing bot TP is adopted by algo ID/clientAlgoId. If none exists,
                # a target is reconstructed from the 15m structure or the existing
                # 0.6% fee-aware net-profit floor; manual SL orders are never touched.
                aid=install_tp_only(api,trade,market_info,hedge)
                mark_tp_verified(state,slot,trade,aid)
                persist(state)
            except Exception as exc:
                # A TP recovery problem belongs to this direction only. Keep the
                # confirmed position intact; block only further entries in this slot.
                record_tp_management_issue(state,slot,trade,exc)
            continue
        if MANUAL_EXIT_MODE or trade.get("exit_mode")=="MANUAL":
            raise RuntimeError("Position management mode migration failed; refusing to skip owner TP rules")
        raise RuntimeError("Unsupported legacy automated-exit position; manual review required")
        profit_plan=trade.get("profit_plan")
        required_stop=profit_plan.get("activeStopAlgoId") if profit_plan else (trade.get("algo_ids") or [None])[0]
        if not required_stop or str(required_stop) not in current_ids:
            halt(state,"Owned position exchange STOP absent: "+sym)
            try:flatten(api,p,hedge)
            except Exception as exc:bot.log("futures_emergency_close_failed",symbol=sym,errorClass=type(exc).__name__)
            raise RuntimeError("Stop lost; emergency close attempted; manual review required")
        if profit_plan:
            try:
                market_info=api.info().get(sym)
                if not market_info:raise RuntimeError("Exchange symbol filters unavailable for profit management")
                manage_profit(api,state,trade,p,hedge,market_info,persist)
            except Exception as exc:
                halt(state,"Staged profit management failed: "+type(exc).__name__)
                bot.log("futures_profit_management_error",symbol=sym,errorClass=type(exc).__name__,error=str(exc)[:220])
                raise
        elif len(trade.get("algo_ids",[]))<2 or str(trade["algo_ids"][1]) not in current_ids:
            halt(state,"Owned position exchange take-profit absent: "+sym)
            raise RuntimeError("Take-profit missing; stop remains, review required")
    unknown=[p for p in actual if not any(matching_position([p],t) for t in owned.values())]
    return unknown



def entry_quantity(wallet, price, market, leverage=30):
    """Size each entry from the owner-configured margin amount × leverage.

    There is intentionally no strategy stop-distance/risk-budget input in this
    mode. Exchange quantity filters and min-notional remain mandatory.
    """
    leverage=float(leverage)
    price=float(price)
    if wallet<=0 or price<=0 or leverage<=0:
        return 0.0
    # quantity_for computes risk_notional = wallet * price / distance.
    # Using price/leverage yields wallet*leverage notional, matching the
    # requested fixed leverage rather than accidentally sizing at ~1x.
    return bot.quantity_for(
        float(wallet), price, price/leverage, market,
        risk_fraction=1.0, margin_fraction=1.0,
        leverage=leverage, cost_rate=0.0
    )


def wallet_assets(api):
    # Available balance is used for NEW position sizing, not total wallet equity.
    rows=api.call("GET","/fapi/v3/balance",signed=True)
    d={row["asset"]:row for row in rows if row.get("asset") in ("USDT","USDC")}
    available={name:float(d.get(name,{}).get("availableBalance",0)) for name in ("USDT","USDC")}
    equity={name:float(d.get(name,{}).get("balance",0)) for name in ("USDT","USDC")}
    return available,equity

def _binance_error_code(exc):
    match=re.search(r'"code"\s*:\s*(-?\d+)',str(exc))
    return int(match.group(1)) if match else None


def reconcile_uncertain_entry(api,pending,attempts=2,retry_delay=0.6):
    """Resolve one persisted market-order intent without ever resubmitting it.

    A missing order query alone is NOT proof of non-execution. Require the
    historical order list, user trades, current positions, standard open
    orders and conditional orders to agree before classifying it as not accepted.
    """
    if (not isinstance(pending,dict) or pending.get("symbol")!="BTCUSDC"
            or not pending.get("clientId") or not pending.get("at")):
        raise RuntimeError("Pending market-order intent is incomplete; manual review required")
    symbol=pending["symbol"]
    client_id=pending["clientId"]
    start_ms=max(0,int(pending["at"])*1000)
    end_ms=int(time.time()*1000)+1000
    last_order=None

    def query_by_client_id():
        try:
            return api.call("GET","/fapi/v1/order",
                            {"symbol":symbol,"origClientOrderId":client_id},signed=True)
        except Exception as exc:
            if _binance_error_code(exc)==-2013:
                return None
            raise

    def query_history():
        rows=api.call("GET","/fapi/v1/allOrders",
                      {"symbol":symbol,"startTime":start_ms,"endTime":end_ms,"limit":1000},
                      signed=True)
        return next((row for row in rows
                     if row.get("clientOrderId")==client_id
                     or row.get("origClientOrderId")==client_id),None)

    def side_effects():
        trades=api.call("GET","/fapi/v1/userTrades",
                        {"symbol":symbol,"startTime":start_ms,"endTime":end_ms,"limit":1000},
                        signed=True)
        recent_trades=[row for row in trades if int(row.get("time",0))>=start_ms]
        positions=api.positions()
        orders=api.call("GET","/fapi/v1/openOrders",{"symbol":symbol},signed=True)
        algos=api.algo_open(symbol)
        return recent_trades,positions,orders,algos

    for attempt in range(max(1,int(attempts))):
        order=query_by_client_id()
        if order is None:
            order=query_history()
        if order is not None:
            last_order=order
            status=str(order.get("status","")).upper()
            executed=float(order.get("executedQty") or 0)
            if status=="FILLED" or (executed>0 and status in
                                    {"CANCELED","EXPIRED","EXPIRED_IN_MATCH"}):
                return {"decision":"filled","order":order,
                        "reason":"Binance order history confirms execution"}
            if status not in {"REJECTED","CANCELED","EXPIRED","EXPIRED_IN_MATCH"}:
                return {"decision":"uncertain","order":order,
                        "reason":"Order remains non-terminal: "+status}
            if executed>0:
                return {"decision":"uncertain","order":order,
                        "reason":"Terminal order has partial execution"}
        trades,positions,orders,algos=side_effects()
        if trades or positions or orders or algos:
            return {"decision":"uncertain","order":last_order,
                    "reason":"Exchange shows trades, positions, or open orders after pending intent",
                    "tradeCount":len(trades),"positionCount":len(positions),
                    "openOrderCount":len(orders),"openAlgoCount":len(algos)}
        if attempt+1 < max(1,int(attempts)):
            time.sleep(max(0,float(retry_delay)))
    return {"decision":"not_accepted","order":last_order,
            "reason":"Client order absent from direct query and order history; no fills, positions or open orders"}



def _wait_for_exchange_position(api,symbol,position_side,attempts=4,retry_delay=0.35):
    """Confirm a just-filled position with bounded retries; a delayed snapshot is not a global risk latch."""
    last_error=None
    for attempt in range(max(1,int(attempts))):
        try:
            rows=api.positions()
            position=next((p for p in rows if p.get("symbol")==symbol
                           and p.get("positionSide","BOTH")==position_side
                           and abs(float(p.get("positionAmt") or 0))>0),None)
            if position is not None:
                return position
        except Exception as exc:
            last_error=type(exc).__name__+": "+str(exc)[:160]
        if attempt+1<attempts:
            time.sleep(max(0.0,float(retry_delay)))
    bot.log("futures_entry_position_confirmation_deferred",
            symbol=symbol,positionSide=position_side,attempts=max(1,int(attempts)),
            lastError=last_error)
    return None


def _clear_resolved_pending_entry_halt(state,client_id,decision):
    allowed={
        "Uncertain market entry; reconciliation failed",
        "Uncertain market entry; reconciliation remains inconclusive",
        "Uncertain market entry after restart; reconciliation failed",
        "Pending market order found or remains uncertain; manual review required",
    }
    reason=state.get("halt_reason")
    if state.get("halt") and reason in allowed:
        state["halt"]=False
        state["halt_reason"]=None
        audit=list(state.get("halt_recovery_audit") or [])
        audit.append({"at":dt.datetime.now(dt.timezone.utc).isoformat(),
            "action":"clear_resolved_pending_market_entry_latch",
            "clientOrderId":client_id,"resolution":decision})
        state["halt_recovery_audit"]=audit[-20:]


def recover_pending_entry(api,state,hedge):
    """Resolve one persisted market-order intent before allowing any later entry."""
    pending=state.get("pending")
    if not pending:
        return "none"
    if not isinstance(pending,dict):
        raise RuntimeError("Pending market-entry ledger is invalid; entry scan remains quarantined")
    resolution=reconcile_uncertain_entry(api,pending)
    decision=resolution.get("decision")
    client_id=pending.get("clientId")
    if decision=="not_accepted":
        state["pending"]=None
        _clear_resolved_pending_entry_halt(state,client_id,decision)
        persist(state)
        bot.log("futures_pending_entry_confirmed_not_accepted",
                clientOrderId=client_id,reason=resolution.get("reason"))
        return "cleared"
    if decision!="filled":
        bot.log("futures_pending_entry_still_uncertain",
                clientOrderId=client_id,reason=resolution.get("reason"))
        return "waiting"

    order=resolution.get("order") or {}
    symbol=str(pending.get("symbol") or order.get("symbol") or "")
    position_side=str(pending.get("positionSide") or "")
    side=str(pending.get("side") or order.get("side") or
             ("BUY" if position_side=="LONG" else "SELL" if position_side=="SHORT" else ""))
    if not symbol or not position_side or side not in ("BUY","SELL"):
        raise RuntimeError("Confirmed pending fill lacks symbol/direction metadata; entry scan remains quarantined")
    position=_wait_for_exchange_position(api,symbol,position_side)
    if position is None:
        # Keep the intent durable. The next cycle re-queries the same client order ID;
        # it must never submit a second market order while this one is unresolved.
        return "waiting"

    slot=position_key(symbol,position_side)
    trade=state.setdefault("live_positions",{}).get(slot)
    prior=trade is not None
    order_id=order.get("orderId")
    client_id=str(client_id or order.get("clientOrderId") or "")
    executed=_finite_positive_float(order.get("executedQty"))
    requested=_finite_positive_float(pending.get("requestedQty") or pending.get("qty"))
    fill_qty=executed or requested or abs(float(position.get("positionAmt") or 0))
    fill_price=(_finite_positive_float(order.get("avgPrice"))
                or _finite_positive_float(pending.get("requestedPrice"))
                or _finite_positive_float(position.get("entryPrice")) or 0.0)
    pending_leverage=float(pending.get("requestedLeverage") or
                           (read_control() or {}).get("leverage") or 30.0)
    requested_margin=_finite_positive_float(pending.get("requestedMarginUSDC"))
    if requested_margin is None and fill_price>0 and pending_leverage>0:
        requested_margin=fill_qty*fill_price/pending_leverage
    if requested_margin is None:
        raise RuntimeError("Confirmed pending fill lacks recoverable margin budget")
    entry_record={"orderId":order_id,"clientOrderId":client_id or None,
        "qty":fill_qty,"price":fill_price,"marginUSDC":requested_margin,
        "leverage":pending_leverage,"atMs":int(time.time()*1000),
        "sourceEventId":pending.get("sourceEventId"),
        "strategyVersion":STRATEGY_VERSION,
        "entryChannel":pending.get("entryChannel"),
        "entryType":pending.get("entryType") or "NEW"}
    if trade is None:
        trade={"symbol":symbol,"side":side,"positionSide":position_side,
            "qty":abs(float(position.get("positionAmt") or 0)),
            "entry":float(position.get("entryPrice") or 0),
            "stop":None,"tp":None,"target_structure":pending.get("targetStructure"),
            "at":int(time.time()),"opened_at_ms":int(time.time()*1000),
            "paper":False,"external":False,"entry_orders":[entry_record],
            "entry_count":1,"base_entry_margin_usdc":requested_margin,
            "base_entry_margin_source":"confirmed_order_request",
            "entry_leverage":pending_leverage,"algo_ids":[],"tp_algo_id":None,
            "profit_plan":None,"exit_mode":"TP_ONLY"}
    else:
        if not _finite_positive_float(trade.get("base_entry_margin_usdc")):
            legacy_base=first_entry_margin_usdc(trade,pending_leverage)
            if legacy_base is None:
                raise RuntimeError("Existing position first-entry margin base cannot be recovered")
            trade["base_entry_margin_usdc"]=legacy_base
            trade["base_entry_margin_source"]="legacy_fill_notional_estimate"
            trade.setdefault("entry_leverage",pending_leverage)
        entries=_entry_ledger(trade)
        duplicate=any(
            (order_id and str(row.get("orderId"))==str(order_id))
            or (client_id and str(row.get("clientOrderId"))==client_id)
            for row in entries
        )
        if not duplicate:
            entries.append(entry_record)
        trade["entry_orders"]=entries
        trade["entry_count"]=len(entries)
        trade["qty"]=abs(float(position.get("positionAmt") or 0))
        trade["entry"]=float(position.get("entryPrice") or trade.get("entry") or 0)
        trade["target_structure"]=pending.get("targetStructure") or trade.get("target_structure")
        trade["external"]=False
        trade["paper"]=False
        trade["exit_mode"]="TP_ONLY"
        trade.setdefault("algo_ids",[])
    trade["tp_exchange_verified"]=False
    state["live_positions"][slot]=trade
    # Both the order fill and its aggregate exchange position are confirmed.
    # Resolve the market-order intent before TP recovery; TP failures use only a
    # direction-level entry quarantine and cannot latch the whole engine.
    state["pending"]=None
    _clear_resolved_pending_entry_halt(state,client_id,"filled")
    persist(state)
    try:
        info=api.info().get(symbol)
        if not info:
            raise RuntimeError("Market filters unavailable while recovering confirmed entry")
        target,structure=structural_take_profit(
            api,trade,float(trade["entry"]),info,
            preferred_structure=pending.get("targetStructure") or trade.get("target_structure"))
        if prior:
            aid=refresh_tp_only(api,trade,info,hedge,target)
        else:
            trade["tp"]=target
            aid=install_tp_only(api,trade,info,hedge)
        trade["tp"]=target if not trade.get("tp_reused_existing") else trade["tp"]
        trade["target_structure"]=structure
        trade["entry_count"]=entry_count(trade)
        persist(state)
        mark_tp_verified(state,slot,trade,aid)
        persist(state)
    except Exception as exc:
        record_tp_management_issue(state,slot,trade,exc)
        bot.log("futures_pending_entry_tp_recovery_failed_directionally",
                symbol=symbol,positionSide=position_side,
                errorClass=type(exc).__name__,error=str(exc)[:220],
                globalHaltUnchanged=bool(state.get("halt")))
    bot.log("futures_pending_entry_recovered",
            symbol=symbol,positionSide=position_side,orderId=order_id,
            entryCount=entry_count(trade),
            tpExchangeVerified=trade.get("tp_exchange_verified") is True)
    return "recovered"

def dynamic_execution_levels(side, entry, reference_entry, reference_stop, target,
                            leverage=30.0, loss_fraction=0.25):
    """Rebase structural stop to confirmed fill, enforcing the existing risk ceiling."""
    entry=float(entry); reference_entry=float(reference_entry)
    reference_stop=float(reference_stop); target=float(target)
    if min(entry,reference_entry,reference_stop,target)<=0 or leverage<=0 or not 0<loss_fraction<1:
        return {"valid":False,"reason":"无效的动态止损止盈参数"}
    if side=="BUY":
        reference_risk=reference_entry-reference_stop
        target_distance=target-reference_entry
        if reference_risk<=0 or target_distance<=0:
            return {"valid":False,"reason":"多单参考止损/止盈方向无效"}
        max_risk=entry*loss_fraction/leverage
        risk=min(reference_risk,max_risk)
        stop=entry-risk
        # Market fills can gap through the prechecked target. Rebase the same
        # structural target distance from the confirmed fill; do not reject a
        # filled position solely because slippage crossed the old target.
        adjusted_target=entry+target_distance
        reward=adjusted_target-entry
    elif side=="SELL":
        reference_risk=reference_stop-reference_entry
        target_distance=reference_entry-target
        if reference_risk<=0 or target_distance<=0:
            return {"valid":False,"reason":"空单参考止损/止盈方向无效"}
        max_risk=entry*loss_fraction/leverage
        risk=min(reference_risk,max_risk)
        stop=entry+risk
        adjusted_target=entry-target_distance
        reward=entry-adjusted_target
    else:
        return {"valid":False,"reason":"无效交易方向"}
    if risk<=0 or reward<=0:
        return {"valid":False,"reason":"成交后保护价位计算无效","stop":stop}
    return {"valid":True,"stop":stop,"tp":adjusted_target,
            "riskDistance":risk,"rewardDistance":reward,
            "rewardRisk":reward/risk}

def enter(api,state,s,qty,info,hedge,leverage):
    sym=s["symbol"]
    pos_side=position_side(s["side"],hedge)
    slot=position_key(sym,pos_side)
    prior=state["live_positions"].get(slot)
    activation=state.get("add_entry_eligibility",{}).get(slot)
    allowed,gate_reason,count=directional_add_eligibility(
        prior,s["side"],float(s.get("execution_price") or s.get("price") or 0),activation)
    if not allowed:
        bot.log("futures_directional_add_blocked",symbol=sym,positionSide=pos_side,
                entryCount=count,reason=gate_reason)
        return False
    if api.positions():
        # Since account is currently flat before first order, only allow previously
        # tracked positions. Manual or foreign positions never become bot-owned.
        positions=api.positions()
        if any(not any(matching_position([p],t) for t in state["live_positions"].values())
               for p in positions):
            raise RuntimeError("Untracked exchange position found; refusing entry")
    api.call("POST","/fapi/v1/leverage",{"symbol":sym,"leverage":leverage},signed=True)
    # The account's CROSSED margin mode is configured outside the entry cycle.
    # Never mutate marginType on every order: Binance can reject that mutation
    # with -4067 while open orders exist, which used to latch the whole engine.
    # Keep the owner's current margin configuration untouched during entry.
    cid="ZLF_"+uuid.uuid4().hex[:22]
    requested_price=float(s.get("execution_price") or s.get("price") or 0)
    requested_margin=float(s.get("entry_margin_usdc") or 0)
    if requested_margin<=0 and requested_price>0 and float(leverage)>0:
        requested_margin=abs(float(qty))*requested_price/float(leverage)
    if requested_margin<=0:
        raise RuntimeError("Entry margin budget is missing; refusing to submit order")
    base_margin=float(s.get("base_entry_margin_usdc") or requested_margin)
    state["pending"]={"symbol":sym,"positionSide":pos_side,"side":s["side"],
        "clientId":cid,"at":int(time.time()),"requestedQty":str(qty),
        "requestedPrice":requested_price,"requestedMarginUSDC":requested_margin,
        "baseEntryMarginUSDC":base_margin,"requestedLeverage":float(leverage),
        "entryType":s.get("entry_type") or "NEW","targetStructure":s.get("targetStructure"),
        "entryChannel":s.get("entryChannel") or s.get("entry_channel") or s.get("setup")}
    persist(state)
    params={"symbol":sym,"side":s["side"],"type":"MARKET","quantity":str(qty),
            "newClientOrderId":cid,"newOrderRespType":"RESULT"}
    if hedge:params["positionSide"]=pos_side
    order_result=None
    try:
        order_result=api.call("POST","/fapi/v1/order",params,signed=True)
    except Exception as submit_exc:
        bot.log("futures_live_entry_submit_error",symbol=sym,clientOrderId=cid,
                errorClass=type(submit_exc).__name__,error=str(submit_exc)[:240])
        try:
            resolution=reconcile_uncertain_entry(api,state["pending"])
        except Exception as reconcile_exc:
            # Keep the pending client order ID as an entry quarantine. A transient
            # reconciliation/API failure must not set the global risk latch.
            bot.log("futures_live_entry_reconcile_deferred",symbol=sym,clientOrderId=cid,
                    submitErrorClass=type(submit_exc).__name__,submitError=str(submit_exc)[:180],
                    reconcileErrorClass=type(reconcile_exc).__name__,reconcileError=str(reconcile_exc)[:180])
            raise RuntimeError("Market entry outcome remains uncertain; pending order retained and new entries quarantined") from submit_exc
        if resolution["decision"]=="not_accepted":
            state["pending"]=None
            persist(state)
            bot.log("futures_live_entry_confirmed_not_accepted",symbol=sym,clientOrderId=cid,
                    submitErrorClass=type(submit_exc).__name__,submitError=str(submit_exc)[:180],
                    reconciliation=resolution["reason"])
            return False
        if resolution["decision"]=="filled":
            order_result=resolution.get("order") or {}
            bot.log("futures_live_entry_confirmed_after_submit_error",symbol=sym,clientOrderId=cid,
                    orderStatus=(order_result or {}).get("status"),
                    executedQty=(order_result or {}).get("executedQty"))
        else:
            bot.log("futures_live_entry_reconciliation_inconclusive",symbol=sym,clientOrderId=cid,
                    submitErrorClass=type(submit_exc).__name__,submitError=str(submit_exc)[:180],
                    reason=resolution.get("reason"),globalHaltUnchanged=bool(state.get("halt")))
            raise RuntimeError("Market entry outcome remains uncertain; pending order retained and new entries quarantined") from submit_exc
    p=_wait_for_exchange_position(api,sym,pos_side)
    if not p:
        # The exchange may have filled while its position snapshot is delayed.
        # Keep the pending client order ID and quarantine later entries; do not
        # convert one stale read into a global runtime/risk latch.
        raise RuntimeError("Entry fill is confirmed or unresolved, but position visibility is delayed; pending order retained for reconciliation")
    entry=float(p["entryPrice"])
    if TP_ONLY_MODE:
        actual_qty=abs(float(p["positionAmt"]))
        record_qty=float((order_result or {}).get("executedQty") or qty)
        record_price=float((order_result or {}).get("avgPrice") or entry)
        order_id=(order_result or {}).get("orderId")
        # Prefer the exchange's order-specific fills when available.
        if order_id:
            try:
                fills=api.call("GET","/fapi/v1/userTrades",
                    {"symbol":sym,"orderId":order_id,"limit":1000},signed=True)
                fills=[x for x in fills if x.get("symbol",sym)==sym
                       and str(x.get("positionSide",pos_side))==str(pos_side)
                       and str(x.get("side",s["side"]))==str(s["side"])]
                fill_qty=sum(float(x.get("qty") or 0) for x in fills)
                fill_quote=sum(float(x.get("qty") or 0)*float(x.get("price") or 0) for x in fills)
                if fill_qty>0 and fill_quote>0:
                    record_qty=fill_qty;record_price=fill_quote/fill_qty
            except Exception as fill_exc:
                bot.log("futures_entry_fill_detail_unavailable_using_order_result",
                        symbol=sym,orderId=order_id,errorClass=type(fill_exc).__name__)
        entry_type=s.get("entry_type") or "NEW"
        signal_event_id=None
        try:
            if s.get("candle_close") is not None and s.get("timing_candle_open") is not None:
                signal_event_id=SignalAudit._event_id(
                    sym,s["side"],STRATEGY_VERSION,
                    int(s["candle_close"]),int(s["timing_candle_open"]),
                    entry_type=entry_type if entry_type == "ADD" else None)
        except (TypeError,ValueError,OverflowError):
            signal_event_id=None
        entry_channel=s.get("entryChannel") or s.get("entry_channel") or s.get("setup")
        entry_margin=float(state.get("pending",{}).get("requestedMarginUSDC") or
                           (s.get("entry_margin_usdc") or 0))
        if entry_margin<=0:
            entry_margin=record_qty*record_price/float(leverage)
        entry_record={"orderId":order_id,"clientOrderId":cid,
            "qty":record_qty,"price":record_price,"marginUSDC":entry_margin,
            "leverage":float(leverage),"atMs":int(time.time()*1000),
            "sourceEventId":signal_event_id,"strategyVersion":STRATEGY_VERSION,
            "entryChannel":entry_channel,"entryType":entry_type}
        if order_id and signal_event_id:
            try:
                BinanceTradeReconciler().record_signal_link(
                    symbol=sym,order_id=order_id,position_side=pos_side,
                    source_event_id=signal_event_id,strategy_version=STRATEGY_VERSION,
                    entry_channel=entry_channel,entry_type=entry_type)
            except Exception as link_exc:
                # Attribution is research metadata; a storage error must not alter
                # a confirmed exchange fill or interrupt TP protection.
                bot.log("futures_trade_signal_link_write_failed",symbol=sym,
                        orderId=order_id,errorClass=type(link_exc).__name__)
        if prior:
            trade=prior
            if not _finite_positive_float(trade.get("base_entry_margin_usdc")):
                legacy_base=first_entry_margin_usdc(trade,leverage)
                if legacy_base is None:
                    raise RuntimeError("Existing position first-entry margin base cannot be recovered")
                trade["base_entry_margin_usdc"]=legacy_base
                trade["base_entry_margin_source"]="legacy_fill_notional_estimate"
                trade.setdefault("entry_leverage",float(leverage))
            entries=_entry_ledger(trade)
            if any(order_id and str(x.get("orderId"))==str(order_id) for x in entries):
                raise RuntimeError("Entry order already exists in durable position ledger")
            entries.append(entry_record)
            trade["entry_orders"]=entries
            trade["entry_count"]=len(entries)
            trade["qty"]=actual_qty
            trade["entry"]=entry
            trade["external"]=False
            trade["paper"]=False
            trade["exit_mode"]="TP_ONLY"
            trade.setdefault("opened_at_ms",_position_opened_at_ms(trade))
            trade.setdefault("at",int(time.time()))
            trade.setdefault("algo_ids",[])
            trade["target_structure"]=s.get("targetStructure")
            state["live_positions"][slot]=trade
            # Consume only the activation corresponding to the filled add.
            state.setdefault("add_entry_eligibility",{}).pop(slot,None)
        else:
            trade={"symbol":sym,"side":s["side"],"positionSide":pos_side,
                "qty":actual_qty,"entry":entry,"stop":None,"tp":None,
                "target_structure":s.get("targetStructure"),"at":int(time.time()),
                "opened_at_ms":int(time.time()*1000),"paper":False,"external":False,
                "entry_orders":[entry_record],"entry_count":1,
                "base_entry_margin_usdc":entry_margin,
                "base_entry_margin_source":"confirmed_order_request",
                "entry_leverage":float(leverage),"algo_ids":[],
                "tp_algo_id":None,"profit_plan":None,"exit_mode":"TP_ONLY"}
            state["live_positions"][slot]=trade
            state.setdefault("add_entry_eligibility",{}).pop(slot,None)
        state["pending"]=None
        persist(state)
        try:
            target,structure=structural_take_profit(
                api,trade,entry,info,
                preferred_structure=s.get("targetStructure") or trade.get("target_structure"))
            if prior:
                aid=refresh_tp_only(api,trade,info,hedge,target)
            else:
                trade["tp"]=target
                aid=install_tp_only(api,trade,info,hedge)
            trade["tp"]=target if not trade.get("tp_reused_existing") else trade["tp"]
            trade["target_structure"]=structure
            trade["entry_count"]=entry_count(trade)
            persist(state)
            mark_tp_verified(state,slot,trade,aid)
            persist(state)
        except Exception as exc:
            record_tp_management_issue(state,slot,trade,exc)
            bot.log("futures_tp_only_refresh_failed_directionally",symbol=sym,side=s["side"],
                    entryCount=entry_count(trade),errorClass=type(exc).__name__,error=str(exc)[:220],
                    globalHaltUnchanged=bool(state.get("halt")))
            # The market fill is confirmed. Keep it in the ledger, but pause only
            # this direction until the exchange confirms its TP on a later cycle.
            return True
        bot.log("futures_live_entry_tp_only",symbol=sym,side=s["side"],qty=trade["qty"],
            entry=trade["entry"],entryCount=entry_count(trade),tp=trade["tp"],
            tpAlgoId=aid,minNetProfitUSDC=trade.get("tp_min_net_profit_usdc"),
            estimatedNetProfitUSDC=trade.get("tp_estimated_net_profit_usdc"),
            floorAdjusted=trade.get("tp_floor_adjusted"),
            structureFallback=trade.get("tp_structure_fallback"),
            structureFallbackReason=trade.get("tp_structure_fallback_reason"),
            stopOrderCreated=False,stopOrdersTouched=False)
        return True
    if MANUAL_EXIT_MODE:
        trade={"symbol":sym,"side":s["side"],"positionSide":pos_side,
            "qty":abs(float(p["positionAmt"])),"entry":entry,"stop":None,"tp":None,
            "at":int(time.time()),"opened_at_ms":int(time.time()*1000),"paper":False,
            "algo_ids":[],"profit_plan":None,"exit_mode":"MANUAL"}
        state["live_positions"][slot]=trade;state["pending"]=None;persist(state);return True
    tp=float(s["tp"])
    filled_levels=dynamic_execution_levels(s["side"],entry,s["price"],s["stop"],tp,leverage,0.25)
    if not filled_levels["valid"]:
        halt(state,"Fill price invalidated the prechecked target/reward-risk; emergency close required")
        try:flatten(api,p,hedge)
        except Exception as exc:bot.log("futures_emergency_close_failed",symbol=sym,errorClass=type(exc).__name__)
        raise RuntimeError("Filled entry no longer satisfies target/reward-risk validation")
    stop=filled_levels["stop"]
    close_side="SELL" if s["side"]=="BUY" else "BUY"
    base={"algoType":"CONDITIONAL","symbol":sym,"side":close_side,
          "closePosition":"true","workingType":"MARK_PRICE"}
    if hedge:base["positionSide"]=pos_side
    try:
        protective=api.call("POST","/fapi/v1/algoOrder",{
            **base,"type":"STOP_MARKET","triggerPrice":bot.price_tick(stop,info),
            "clientAlgoId":"ZLS_"+uuid.uuid4().hex[:22]},signed=True)
        if not protective.get("algoId"):raise RuntimeError("STOP response has no algoId")
    except Exception:
        halt(state,"Exchange STOP placement failed")
        try:flatten(api,p,hedge)
        except Exception as exc:bot.log("futures_emergency_close_failed",symbol=sym,errorClass=type(exc).__name__)
        raise
    try:
        plan=build_plan(s["side"],entry,stop,abs(float(p["positionAmt"])),info,bot.TAKER_FEE,bot.PAPER_SLIPPAGE)
    except Exception:
        halt(state,"Staged profit plan invalid after fill; protective STOP retained")
        try:flatten(api,p,hedge)
        except Exception as exc:bot.log("futures_emergency_close_failed",symbol=sym,errorClass=type(exc).__name__)
        raise
    trade={"symbol":sym,"side":s["side"],"positionSide":pos_side,
       "qty":abs(float(p["positionAmt"])),"entry":entry,"stop":stop,
       "tp":float(plan["tp2"]["triggerPrice"]),"at":int(time.time()),
       "opened_at_ms":int(time.time()*1000),"paper":False,
       "algo_ids":[protective["algoId"]],"profit_plan":plan}
    plan["activeStopAlgoId"]=protective["algoId"]
    state["live_positions"][slot]=trade;state["pending"]=None;persist(state)
    try:install_targets(api,state,trade,hedge,persist)
    except Exception:
        halt(state,"Staged take-profit orders incomplete; protective STOP retained")
        raise
    bot.log("futures_live_entry_protected",symbol=sym,side=s["side"],qty=qty,stop=stop,
        tp1=plan["tp1"]["triggerPrice"],tp2=plan["tp2"]["triggerPrice"],profitPlan=plan["version"])
    return True

def tick(api,state,hedge):
    controls=read_control()
    active=live_control.read()["enabled"]
    if bot.KILL_FILE.exists():
        halt(state,"Kill file present")
        return
    # A persisted market-order intent is a hard entry quarantine, not a global risk latch.
    # Reconcile the same client ID first; no new/add order may be considered in this cycle.
    if state.get("pending"):
        try:
            pending_result=recover_pending_entry(api,state,hedge)
        except Exception as exc:
            record_cycle_error(state,exc)
            pending_result="waiting"
        if pending_result!="none":
            state["last_scan"]={"status":"WAIT",
                "reason":("待确认市价单已确认并完成恢复" if pending_result=="recovered" else
                          "存在未决市价单，正在按原 clientOrderId 对账；本轮禁止重复开仓/补仓"),
                "pendingOrderUncertain":bool(state.get("pending")),
                "updatedAt":int(time.time())}
            persist(state)
            return
    # Daily stop counter follows Shanghai calendar days; only its own daily latch auto-resets.
    today=dt.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    if state.get("day")!=today:
        state["day"]=today
        state["daily_stop_losses"]=0
        if state.get("halt_reason")=="daily_ten_consecutive_losses":
            state["halt"]=False
            state["halt_reason"]=None
        persist(state)
    # Owner-selected execution mode: no bot-managed exit or risk latch.
    # Preserve durable position/pending records for display and audit only.
    # Existing owner positions occupy their own direction slots; they are never a reason to block live mode.
    exchange_positions=api.positions()
    adopt_exchange_positions(exchange_positions,state,hedge)
    unknown=reconcile(api,state,hedge,exchange_positions)
    recover_stale_manual_exit_lock(state)
    block_reason=None
    if unknown:
        block_reason="检测到非 BTCUSDC 仓位，当前机器人不管理该交易对"
    if state.get("halt"):
        block_reason="运维锁定："+str(state.get("halt_reason") or "需人工检查")
    elif not hedge:
        block_reason="需要先在币安账户启用双向持仓模式，才能同时持有一笔多单和一笔空单"
    elif not active:
        block_reason="实盘下单开关关闭，仅展示信号，不会提交订单"
    margin_usdc=live_settings.read()["margin_usdc"]
    if not block_reason and (margin_usdc is None or margin_usdc<=0):
        block_reason="请先在前台设置每笔投入保证金（USDC）"
    markets=api.info()
    candidates=[]
    for sym in SYMBOLS:
        market=markets.get(sym)
        if not market or market.get("status")!="TRADING" or market.get("contractType")!="PERPETUAL" or market.get("marginAsset")!=bot.margin_asset(sym):
            state["last_scan"]={"status":"BLOCKED","reason":"BTCUSDC 合约市场状态或保证金币种不符合交易要求","updatedAt":int(time.time())}
            persist(state);continue
        c4h=api.candles(sym,"4h",250);c1h=api.candles(sym,"1h",100)
        c15=api.candles(sym,"15m",100)
        c5=api.candles(sym,"5m",100)
        c1m=MARKET_STREAM.get_klines("1m",80) if MARKET_STREAM else None
        api.candle_sources["1m"]="websocket" if c1m is not None else "websocket_auxiliary_waiting"
        now_ms=int(time.time()*1000)
        manage_dynamic_take_profit(api,state,sym,market,c15,hedge,now_ms)
        raw_new_candidates=user_strategy_signals(c4h,c1h,c15,c5,c1m=c1m)
        new_candidates=[x for x in raw_new_candidates if add_entry_signal_is_fresh(x,now_ms)]
        new_by_side={x["side"]:x for x in new_candidates}
        stale_new_count=len(raw_new_candidates)-len(new_candidates)
        diag=strategy_diagnose(c4h,c1h,c15,c5,c1m=c1m)
        # Per-side candidate freshness is separate from the existing add-entry monitor.
        side_diags=diag.setdefault("sideDiagnostics",{})
        for entry_side in ("BUY","SELL"):
            side_diag=side_diags.get(entry_side)
            if not isinstance(side_diag,dict): continue
            fresh_candidate=new_by_side.get(entry_side)
            raw_candidate=side_diag.get("signal")
            side_diag["signalFresh"]=bool(fresh_candidate)
            if fresh_candidate:
                side_diag["status"]="SIGNAL"
                side_diag["signal"]=fresh_candidate
                side_diag["reason"]="有效新开仓候选："+str(fresh_candidate.get("setup") or fresh_candidate.get("entryChannel"))
            elif raw_candidate:
                side_diag["status"]="STALE"
                side_diag["signal"]=None
                side_diag["reason"]="形态出现但已超出15分钟/5分钟有效窗口，本轮不允许执行"
        diag["signals"]=list(new_by_side.values())
        diag["signalSides"]=list(new_by_side.keys())
        diag["signal"]=next(iter(new_by_side.values()),None)
        diag["side"]=diag["signal"]["side"] if diag["signal"] else None
        diag["status"]="SIGNAL" if new_by_side else "WAIT"
        diag["reason"]=("多空独立候选："+", ".join(new_by_side.keys()) if new_by_side else "多空新开仓扫描完成，当前无有效候选")
        add_diagnostics=user_add_signals(c15,c5,now_ms)
        gate_price=float(api.mark(sym))
        add_by_side={}
        for add_side,add_diag in add_diagnostics.items():
            add_candidate=add_diag.get("signal")
            if add_candidate and add_entry_signal_is_fresh(add_candidate,now_ms):
                signal_price=float(add_candidate.get("price") or 0)
                max_chase=float(add_candidate.get("max_chase_distance_usdc") or 0)
                chase_distance=(max(0.0,gate_price-signal_price) if add_side=="BUY"
                                else max(0.0,signal_price-gate_price))
                if max_chase>0 and chase_distance>max_chase:
                    add_diag["signalFresh"]=False
                    add_diag["reason"]="15分钟结构仍有效，但价格已超出追价保护范围；等待下一轮15分钟结构"
                    add_diag["checks"]["追价保护"]=(
                        "拦截：当前价格较15分钟信号价已顺向移动"+
                        str(round(chase_distance,4))+" USDC，超过上限"+
                        str(round(max_chase,4))+" USDC")
                    add_diag["executionGate"]={"allowed":False,"reason":"CHASE_LIMIT_EXCEEDED",
                        "currentPrice":gate_price,"signalPrice":signal_price,
                        "chaseDistanceUSDC":round(chase_distance,8),
                        "maxChaseDistanceUSDC":round(max_chase,8)}
                    add_diag["signal"]=None
                else:
                    add_by_side[add_side]=add_candidate
                    add_diag["signalFresh"]=True
                    add_diag["checks"]["追价保护"]="通过：当前价格未超出追价上限"
                    add_diag["executionGate"]={"allowed":True,
                        "chaseDistanceUSDC":round(chase_distance,8),
                        "maxChaseDistanceUSDC":round(max_chase,8)}
            elif add_candidate:
                add_diag["signalFresh"]=False
                add_diag["reason"]="补仓形态已出现，但信号已超出有效窗口"
                add_diag["checks"]["追价保护"]="未通过：15分钟/5分钟信号已过期"
                add_diag["signal"]=None
            else:
                add_diag["signalFresh"]=False
        volatility_reference=add_entry_volatility_reference(c1h,gate_price,now_ms)
        preview=None
        preview_qty=0.0
        preview_status="等待有效的方向和入场条件"
        structure=diag.get("structureTargetPrice")
        if diag.get("side") in ("BUY","SELL"):
            if margin_usdc is None or margin_usdc<=0:
                preview_status="请先在前台设置每笔保证金"
            else:
                try:
                    preview_qty=entry_quantity(margin_usdc,gate_price,market,controls["leverage"])
                    if preview_qty<=0:
                        preview_status="当前金额对应数量未达到币安最小下单量或精度要求"
                    elif structure is not None:
                        preview=estimate_structural_take_profit(
                            diag["side"],gate_price,preview_qty,structure,market)
                        preview_status="按当前价格、保证金、数量精度及双边手续费/滑点估算；成交后按真实均价和数量重算"
                    else:
                        floor_usdc=minimum_net_profit_floor_usdc(gate_price,preview_qty,market)
                        floor_target=minimum_net_profit_target(
                            diag["side"],gate_price,preview_qty,market,floor_usdc)
                        floor_net=estimate_tp_net_profit(
                            diag["side"],gate_price,preview_qty,floor_target,market)
                        rounded_preview_qty=float(_tp_quantity_text(preview_qty,market))
                        preview={"structure":None,"target":floor_target,
                                 "estimated_net_profit_usdc":round(floor_net,8),
                                 "minimum_net_profit_usdc":round(floor_usdc,8),
                                 "minimum_net_profit_pct":MIN_NET_PROFIT_NOTIONAL_PCT,
                                 "position_notional_usdc":round(rounded_preview_qty*gate_price,8),
                                 "floor_adjusted":True}
                        preview_status="无有效15分钟结构位；按总持仓名义价值0.6%及双边成本估算兜底；成交后按真实持仓重算"
                except Exception as exc:
                    preview_status="暂不可估算："+str(exc)[:100]
        # Distance activation is independent from either signal engine. Once crossed,
        # the strict 6.5%/8.5% adverse-distance eligibility remains latched until a fill.
        for gate_side in ("BUY","SELL"):
            gate_slot=position_key(sym,position_side(gate_side,hedge))
            gate_trade=state["live_positions"].get(gate_slot)
            if gate_trade and refresh_add_entry_eligibility(
                    state,gate_slot,gate_trade,gate_side,gate_price):
                activation=state["add_entry_eligibility"][gate_slot]
                events=state.setdefault("add_entry_history",[])
                events.append({"event":"DISTANCE_TRIGGERED","side":gate_side,
                    "positionSide":gate_trade.get("positionSide"),
                    "entryCount":activation["entryCount"],
                    "triggerPrice":activation["triggerPrice"],
                    "referencePrice":activation["referencePrice"],
                    "distanceUSDC":activation["distanceUSDC"],
                    "requiredDistanceUSDC":activation["requiredDistanceUSDC"],
                    "distancePct":activation["distancePct"],
                    "requiredDistancePct":activation["requiredDistancePct"],
                    "ruleVersion":activation["ruleVersion"],
                    "at":activation["triggeredAt"]})
                state["add_entry_history"]=events[-100:]
                persist(state)
                bot.log("futures_directional_add_eligibility_activated",
                    symbol=sym,positionSide=gate_trade.get("positionSide"),
                    entryCount=activation["entryCount"],triggerPrice=activation["triggerPrice"],
                    referencePrice=activation["referencePrice"],
                    distanceUSDC=activation["distanceUSDC"],distancePct=activation["distancePct"],
                    requiredDistancePct=activation["requiredDistancePct"])
        stream_quote=MARKET_STREAM.snapshot() if MARKET_STREAM else {}
        latest_mark=MARKET_STREAM.latest_mark(max_age=3.0) if MARKET_STREAM else None
        state["last_scan"]={**diag,"status":"WAIT",
            "reason":diag.get("reason") or diag.get("note") or "等待独立新开仓信号",
            "updatedAt":int(time.time()),"symbol":sym,
            "lastPrice":float(latest_mark if latest_mark is not None else (c15[-1][4] if c15 else 0)) or None,
            "marketDataSource":"websocket" if latest_mark is not None else "rest_fallback",
            "structureTargetPrice":structure,
            "estimatedTakeProfitPrice":preview.get("target") if preview else None,
            "estimatedTakeProfitNetUSDC":preview.get("estimated_net_profit_usdc") if preview else None,
            "estimatedTakeProfitFloorAdjusted":preview.get("floor_adjusted") if preview else None,
            "estimatedTakeProfitEntryPrice":gate_price if preview else None,
            "estimatedTakeProfitQty":preview_qty if preview else None,
            "estimatedTakeProfitStatus":preview_status,
            "marketStream":stream_quote,"candleDataSources":dict(api.candle_sources),
            "addEntryVolatility":volatility_reference,
            "staleStrategySignalsDiscarded":stale_new_count,
            "entryStrategyMode":"DUAL_SIDE_TREND_PRIORITY_V4_2",
            "newEntryCandidates":new_candidates,
            "newEntryDiagnostics":diag,
            "addEntryDiagnostics":add_diagnostics,
            "newEntrySignalSides":list(new_by_side.keys())}
        for side in ("BUY","SELL"):
            slot=position_key(sym,position_side(side,hedge))
            existing=state["live_positions"].get(slot)
            # Existing directions consume only their independent reversal/add signal.
            # Flat directions consume only the original V3.1 new-entry signal.
            candidate=(add_by_side.get(side) if existing else new_by_side.get(side))
            if not candidate:
                continue
            candidate=dict(candidate)
            candidate["symbol"]=sym
            candidate["entry_type"]="ADD" if existing else "NEW"
            key=f"{sym}-{position_side(side,hedge)}-{candidate['entry_type']}-{candidate.get('candle_close')}-{candidate.get('timing_candle_open')}"
            if state["last_signals"].get(slot)==key:
                continue
            execution_price=float(api.mark(sym))
            activation=state.get("add_entry_eligibility",{}).get(slot)
            allowed,gate_reason,prior_count=directional_add_eligibility(
                existing,side,execution_price,activation)
            if allowed:
                candidate["execution_price"]=execution_price
                candidate["add_entry_count"]=prior_count+1
                if existing and prior_count>0:
                    record_add_entry_event(state,"READY",slot,existing,
                        signalKey=key,entryCount=prior_count+1,
                        signalCandleOpenAt=candidate.get("candle_close"),
                        signalAgeSeconds=max(0,round((now_ms-int(candidate.get("candle_close") or 0))/1000,1)),
                        referencePrice=(activation or {}).get("referencePrice"),
                        distanceUSDC=(activation or {}).get("distanceUSDC"),
                        requiredDistanceUSDC=(activation or {}).get("requiredDistanceUSDC"),
                        distancePct=(activation or {}).get("distancePct"),
                        requiredDistancePct=(activation or {}).get("requiredDistancePct"),
                        addSignalSetup=candidate.get("setup15"),
                        addSignalTrigger=candidate.get("trigger5"))
                candidates.append((candidate,key,market,slot))
            else:
                state["last_scan"].setdefault("addEntryGates",{})[side]={
                    "allowed":False,"entryCount":prior_count,"reason":gate_reason,
                    "executionPrice":execution_price}
                bot.log("futures_directional_add_gate_wait",symbol=sym,positionSide=position_side(side,hedge),
                        entryCount=prior_count,price=execution_price,reason=gate_reason)
        if new_candidates:
            first=new_candidates[0]
            state["last_scan"].update({"newEntrySignalSide":first["side"],
                "newEntrySignalPrice":first["price"],"newEntrySignalFresh":True})
        if candidates:
            first_candidate=candidates[0][0]
            state["last_scan"].update({"status":"SIGNAL","side":first_candidate["side"],
                "signalPrice":first_candidate.get("price"),
                "signalType":first_candidate.get("entry_type"),"signalFresh":True,
                "reason":("独立补仓信号与原有价格距离资格均通过" if first_candidate.get("entry_type")=="ADD"
                          else "V3.1新开仓信号通过"),
                "setup":first_candidate.get("setup15") or first_candidate.get("setup"),
                "exitMode":"TP_ONLY_NO_SL"})
        elif new_candidates:
            state["last_scan"].update({"status":"WAIT","reason":"新开仓信号已出现；当前方向已有持仓或执行条件未满足"})
        # Research-only audit: record both directions after the V4.2 filters have
        # run, including stale/WAIT outcomes and the raw candidate before freshness
        # rejection. This never mutates the order state or strategy decisions.
        try:
            audit_c15, _ = _closed_klines(c15, now_ms)
            audit_c5, _ = _closed_klines(c5, now_ms)
            audit_decisions = {}
            queued_sides = {item[0].get("side") for item in candidates}
            add_gates = state["last_scan"].get("addEntryGates") or {}
            for audit_side in ("BUY", "SELL"):
                audit_slot = position_key(sym, position_side(audit_side, hedge))
                audit_existing = state["live_positions"].get(audit_slot)
                if block_reason:
                    decision_status = "BLOCKED_GLOBAL"
                    decision_reason = block_reason
                elif audit_side in queued_sides:
                    decision_status = "ENTRY_ELIGIBLE"
                    decision_reason = "信号及本轮方向执行门槛通过，进入后续下单流程"
                elif audit_existing:
                    decision_status = "WAIT_ADD"
                    decision_reason = (add_gates.get(audit_side) or {}).get("reason") or (
                        (add_diagnostics.get(audit_side) or {}).get("reason") or
                        "已有同方向持仓，等待独立补仓信号及补仓资格")
                elif audit_side in new_by_side:
                    decision_status = "SIGNAL_NOT_QUEUED"
                    decision_reason = "新开仓候选有效，但未进入本轮执行队列（可能已处理过该信号键）"
                else:
                    decision_status = "NO_NEW_ENTRY_SIGNAL"
                    decision_reason = (side_diags.get(audit_side) or {}).get("reason") or "本轮没有有效新开仓候选"
                queued_candidate = next(
                    (item[0] for item in candidates if item[0].get("side") == audit_side),
                    None,
                )
                audit_decisions[audit_side] = {
                    "status": decision_status,
                    "reason": str(decision_reason)[:500],
                    "liveSwitchEnabled": bool(active),
                    "hasOpenPosition": bool(audit_existing),
                    "entryType": queued_candidate.get("entry_type") if queued_candidate else None,
                    "newEntryCandidateFresh": audit_side in new_by_side,
                    "addEntryCandidateFresh": bool((add_diagnostics.get(audit_side) or {}).get("signalFresh")),
                    "distanceGate": add_gates.get(audit_side),
                }
            raw_candidate_map = {str(item.get("side")): item for item in raw_new_candidates
                                 if isinstance(item, dict) and item.get("side") in ("BUY", "SELL")}
            audit_result = SIGNAL_AUDIT.record_scan(
                symbol=sym,
                strategy_version=STRATEGY_VERSION,
                now_ms=now_ms,
                candle_15m_open_ms=int(audit_c15[-1][0]) if audit_c15 else None,
                candle_5m_open_ms=int(audit_c5[-1][0]) if audit_c5 else None,
                price=float(latest_mark if latest_mark is not None else gate_price),
                side_diagnostics=side_diags,
                raw_candidates_by_side=raw_candidate_map,
                execution_decisions=audit_decisions,
                add_diagnostics=add_diagnostics,
            )
            if audit_result["inserted"]:
                bot.log("futures_signal_audit_recorded", symbol=sym,
                        inserted=audit_result["inserted"], strategyVersion=STRATEGY_VERSION)
        except Exception as audit_exc:
            # Audit failures must never interrupt scanning, position reconciliation,
            # TP maintenance, or the existing order flow.
            bot.log("futures_signal_audit_write_failed",
                    errorClass=type(audit_exc).__name__, error=str(audit_exc)[:180])
        persist(state)
        if block_reason:
            continue
    if candidates:
        available,equity=wallet_assets(api)
    else:
        available={}
    for s,key,market,slot in candidates:
        if not live_control.read()["enabled"]:break
        sym=s["symbol"]
        if not claim_signal_for_entry(state,slot,key,True):
            continue
        state["last_scan"]={"status":"CANDIDATE","reason":"当前15分钟策略信号与已激活的方向补仓资格均满足，正在核验交易所数量规则",
                            "side":s["side"],"signalPrice":s["price"],
                            "entryCount":s.get("add_entry_count",1),
                            "executionPrice":s.get("execution_price"),
                            "setup":s.get("setup"),"exitMode":"TP_ONLY_NO_SL","updatedAt":int(time.time())}
        persist(state)
        price=float(s.get("execution_price") or api.mark(sym))
        state["last_scan"]["lastPrice"]=price
        # Entry-only execution: use the current mark price; do not apply
        # stop/target/reward-risk or chase-price filters.
        state["last_scan"]["executionLevels"]={"valid":True,"entryPrice":price,"exitMode":"MANUAL"}
        asset=bot.margin_asset(sym)
        wallet=available[asset]
        prior_trade=state["live_positions"].get(slot)
        prior_count=entry_count(prior_trade) if prior_trade else 0
        if prior_count>0:
            base_margin=first_entry_margin_usdc(prior_trade,controls["leverage"])
            if base_margin is None or base_margin<=0:
                state["last_scan"].update({"status":"BLOCKED",
                    "reason":"无法确认该方向第一笔实际保证金基准，已阻止补仓"})
                persist(state);continue
            if not _finite_positive_float(prior_trade.get("base_entry_margin_usdc")):
                prior_trade["base_entry_margin_usdc"]=base_margin
                prior_trade["base_entry_margin_source"]="legacy_fill_notional_estimate"
                prior_trade.setdefault("entry_leverage",float(controls["leverage"]))
                persist(state)
            order_margin_usdc=entry_margin_for_count(base_margin,prior_count)
        else:
            base_margin=margin_usdc
            order_margin_usdc=margin_usdc
        if order_margin_usdc is None or order_margin_usdc<=0:
            state["last_scan"].update({"status":"BLOCKED","reason":"该方向补仓保证金预算无效，已阻止下单"})
            persist(state);continue
        # All amounts are margin budgets. Order notional remains budget × leverage.
        # Active directions use their locked first-entry base; only new directions
        # read the current default amount from the settings panel.
        if order_margin_usdc>wallet:
            state["last_scan"].update({"status":"BLOCKED",
                "reason":"本次计划保证金 "+format(order_margin_usdc,".4f")+" USDC 超过当前 USDC 可用余额"})
            persist(state);continue
        s["entry_margin_usdc"]=order_margin_usdc
        s["base_entry_margin_usdc"]=base_margin
        q=entry_quantity(order_margin_usdc,price,market,controls["leverage"])
        if q<=0:
            state["last_scan"].update({"status":"BLOCKED","reason":"该保证金对应的下单数量未达到币安最小下单量或精度要求"})
            persist(state);continue
        state["last_scan"].update({"status":"ORDERING","reason":"15分钟信号与补仓条件通过，正在提交订单"})
        if entry_count(state["live_positions"].get(slot,{}))>0:
            record_add_entry_event(state,"ORDER_PENDING",slot,state["live_positions"].get(slot),
                                   signalKey=key,entryCount=s.get("add_entry_count",entry_count(state["live_positions"].get(slot,{}))+1),
                                   executionPrice=price,requestedQty=q)
        persist(state)
        try:
            entered=enter(api,state,s,q,market,hedge,controls["leverage"])
        except Exception as entry_exc:
            if entry_count(state["live_positions"].get(slot,{}))>0:
                record_add_entry_event(state,"FAILED",slot,state["live_positions"].get(slot),
                    signalKey=key,entryCount=s.get("add_entry_count",entry_count(state["live_positions"].get(slot,{}))+1),
                    errorClass=type(entry_exc).__name__,error=str(entry_exc)[:180])
                persist(state)
            raise
        if not entered:
            if entry_count(state["live_positions"].get(slot,{}))>0:
                record_add_entry_event(state,"ORDER_REJECTED",slot,state["live_positions"].get(slot),
                    signalKey=key,entryCount=s.get("add_entry_count",entry_count(state["live_positions"].get(slot,{}))+1),
                    executionPrice=price,requestedQty=q)
            state["last_scan"].update({"status":"BLOCKED","reason":"交易所已确认本次订单未被接受；本根15分钟信号不重复提交"})
            persist(state)
            continue
        filled_trade=state["live_positions"].get(slot)
        if filled_trade and entry_count(filled_trade)>1:
            record_add_entry_event(state,"FILLED",slot,filled_trade,
                signalKey=key,fillAveragePrice=filled_trade.get("entry"),
                positionQty=filled_trade.get("qty"),takeProfit=filled_trade.get("tp"))
        filled_trade=state["live_positions"].get(slot,{})
        tp_verified=filled_trade.get("tp_exchange_verified") is True
        state["last_scan"].update({"status":"POSITION_OPEN",
            "reason":("开仓已执行；该方向止盈已按最新15分钟结构更新，机器人不管理止损"
                      if tp_verified else "开仓成交已确认；该方向止盈正在恢复核验，已暂停该方向后续开仓/补仓，另一方向独立评估"),
            "entryCount":entry_count(filled_trade),
            "takeProfit":filled_trade.get("tp")})
        persist(state)
        available,_=wallet_assets(api)

def main():
    # Migrate legacy transient-cycle locks before making any outbound request.
    state=load()
    clear_legacy_transient_cycle_halt(state)
    api=bot.API()
    api.server_time()
    state=load()
    if state.get("pending"):
        bot.log("futures_live_startup_pending_reconciliation_started",
                clientOrderId=state["pending"].get("clientId"),
                liveSwitchPreserved=True)
        try:
            hedge_for_pending=str(api.call("GET","/fapi/v1/positionSide/dual",signed=True)
                                  .get("dualSidePosition")).lower()=="true"
            pending_result=recover_pending_entry(api,state,hedge_for_pending)
        except Exception as exc:
            # Keep the durable pending intent. Startup continues in read/reconcile
            # mode; tick() quarantines all later entries and retries this same ID.
            pending_result="waiting"
            bot.log("futures_live_startup_pending_reconciliation_deferred",
                    clientOrderId=state["pending"].get("clientId"),
                    errorClass=type(exc).__name__,error=str(exc)[:220])
        if state.get("pending"):
            bot.log("futures_live_startup_pending_still_quarantined",
                    clientOrderId=state["pending"].get("clientId"),result=pending_result)
        else:
            bot.log("futures_live_startup_pending_resolved",result=pending_result)
    global HEDGE_MODE
    hedge=str(api.call("GET","/fapi/v1/positionSide/dual",signed=True).get("dualSidePosition")).lower()=="true"
    HEDGE_MODE=hedge
    # Adopt current positions, then reconcile their existing exchange TP orders.
    # This must happen before clearing the known stale TypeError latch so recovery
    # is allowed only after every occupied direction has a verified active TP ID.
    exchange_positions=api.positions()
    if not state.get("pending"):
        adopt_exchange_positions(exchange_positions,state,hedge)
    # If a client order remains unresolved, reconcile already-owned positions only.
    # Do not adopt an unclassified exchange position while the pending intent owns it.
    reconcile(api,state,hedge,exchange_positions)
    recover_stale_manual_exit_lock(state)
    global MARKET_STREAM
    from market_stream import MarketStream
    MARKET_STREAM=MarketStream()
    api.market_stream=MARKET_STREAM
    try:
        MARKET_STREAM.seed_klines("1m",api.candles("BTCUSDC","1m",80))
    except Exception as exc:
        bot.log("futures_1m_auxiliary_history_seed_failed",errorClass=type(exc).__name__,error=str(exc)[:160])
    MARKET_STREAM.start()
    bot.log("futures_live_monitor_started",symbols=SYMBOLS,hedgeMode=hedge,armed=False,
            marketFeed="Binance USD-M WebSocket markPrice@1s + aggTrade + kline_1m/5m/15m/1h/4h")
    while True:
        try:tick(api,state,hedge)
        except Exception as exc:
            # A failed polling cycle is not a strategy risk lock. Do not latch
            # state["halt"] and do not switch off the owner's live-order control.
            # The next cycle retries; uncertain orders and TP integrity remain
            # guarded by their explicit reconciliation paths inside tick().
            record_cycle_error(state,exc)
        time.sleep(bot.LOOP_SECONDS)

def add_entry_monitor_snapshot(state,quotes,configured_margin_usdc=None,leverage=30.0):
    """Read-only explanation of price/signal gates and locked per-direction margin schedule."""
    scan=state.get("last_scan") or {}
    quote=((quotes or {}).get("symbols") or {}).get("BTCUSDC") or {}
    price=scan.get("lastPrice")
    if price is None:
        price=quote.get("price")
    try:
        price=float(price) if price is not None else None
        if price is not None and not price>0:
            price=None
    except (TypeError,ValueError,OverflowError):
        price=None
    scan_at=int(scan.get("updatedAt") or 0)
    scan_fresh=bool(scan_at and 0<=time.time()-scan_at<=90)
    signal_status=str(scan.get("status") or "")
    signal_side=str(scan.get("side") or "").upper()
    signal_fresh=scan_fresh and signal_status in ("SIGNAL","CANDIDATE","ORDERING")
    result={}
    positions=state.get("live_positions") or {}
    for side in ("BUY","SELL"):
        slot,trade=next(((key,value) for key,value in positions.items()
            if value.get("symbol")=="BTCUSDC"
            and str(value.get("side") or "").upper()==side), (None,None))
        count=entry_count(trade) if trade else 0
        expected=count+1
        base_margin=(first_entry_margin_usdc(trade,leverage) if trade else
                     _finite_positive_float(configured_margin_usdc))
        next_margin=entry_margin_for_count(base_margin,count) if base_margin is not None else None
        second_margin=entry_margin_for_count(base_margin,1) if base_margin is not None else None
        third_margin=entry_margin_for_count(base_margin,2) if base_margin is not None else None
        margin_base_source=("saved_first_entry" if trade and _finite_positive_float(trade.get("base_entry_margin_usdc"))
                            else "legacy_fill_estimate" if trade and base_margin is not None
                            else "current_default" if not trade and base_margin is not None else "unavailable")
        required_pct=SECOND_ENTRY_DISTANCE_PCT if count==1 else THIRD_ENTRY_DISTANCE_PCT if count==2 else None
        reference=None
        if trade and count==1:
            rows=_entry_ledger(trade)
            reference=float(rows[0].get("price") or trade.get("entry") or 0) if rows else None
        elif trade and count==2:
            reference=float(trade.get("entry") or 0)
        required=(float(Decimal(str(reference))*Decimal(str(required_pct))/Decimal("100"))
                  if reference and reference>0 and required_pct is not None else None)
        distance=None
        distance_pct=None
        if price is not None and reference and reference>0 and required_pct is not None:
            distance=max(0.0,(reference-price) if side=="BUY" else (price-reference))
            distance_pct=distance/reference*100.0
        activation=(state.get("add_entry_eligibility") or {}).get(slot) if slot else None
        activation_valid=(isinstance(activation,dict) and
            activation.get("entryCount")==expected and activation.get("side")==side
            and activation.get("ruleVersion")==ADD_ENTRY_RULE_VERSION)
        threshold_met=bool(activation_valid)
        add_diag=(scan.get("addEntryDiagnostics") or {}).get(side) or {}
        add_candidate=add_diag.get("signal") or {}
        add_signal_fresh=bool(scan_fresh and add_diag.get("signalFresh") is True and add_candidate.get("side")==side)
        signal_matched=bool(add_signal_fresh)
        if not trade:
            status="NO_POSITION"
            reason="当前方向没有持仓，补仓规则尚不适用"
        elif count>=MAX_ENTRIES_PER_DIRECTION:
            status="LIMIT_REACHED"
            reason="该方向已达到3笔上限"
        elif price is None or reference is None or not scan_fresh:
            status="DATA_UNAVAILABLE"
            reason="行情或策略扫描数据暂不可用，不能确认补仓条件"
        elif threshold_met and signal_matched:
            status="READY"
            reason="价格距离已触发，且出现同方向策略信号"
        elif threshold_met:
            status="WAIT_SIGNAL"
            reason="价格距离已触发，等待同方向策略信号"
        else:
            reason="等待价格不利偏离严格超过"+str(required_pct)+"%"
            status="WAIT_DISTANCE"
        result["LONG" if side=="BUY" else "SHORT"]={
            "side":side,"positionSide":trade.get("positionSide") if trade else ("LONG" if side=="BUY" else "SHORT"),
            "entryCount":count,"maxEntries":MAX_ENTRIES_PER_DIRECTION,
            "nextEntryCount":expected if required is not None else None,
            "firstEntryMarginUSDC":base_margin,
            "nextEntryMarginUSDC":next_margin,
            "secondEntryMarginUSDC":second_margin,
            "thirdEntryMarginUSDC":third_margin,
            "entryMarginBaseSource":margin_base_source,
            "entryMarginRuleVersion":ADD_ENTRY_MARGIN_RULE_VERSION,
            "currentPrice":price,"referencePrice":reference,
            "currentAdverseDistanceUSDC":distance,"requiredDistanceUSDC":required,
            "currentAdverseDistancePct":distance_pct,"requiredDistancePct":required_pct,
            "thresholdTriggered":threshold_met,"signalMatched":signal_matched,
            "canAdd":bool(status=="READY"),"status":status,"reason":reason,
            "activation":activation if activation_valid else None,
            "volatilityReference":(scan.get("addEntryVolatility") or {}),
            "distanceInATR":(round(distance/float((scan.get("addEntryVolatility") or {}).get("atrUSDC")),3)
                if distance is not None and float((scan.get("addEntryVolatility") or {}).get("atrUSDC") or 0)>0 else None),
            "scanUpdatedAt":scan_at or None,"scanFresh":scan_fresh,
            "signalAgeSeconds":(max(0,round((time.time()*1000-int(add_candidate.get("candle_close") or 0))/1000,1))
                if add_candidate.get("candle_close") else None),
            "signalFresh":add_signal_fresh,
            "addSignalStatus":add_diag.get("status"),
            "addSignalReason":add_diag.get("reason"),
            "addSignalChecks":add_diag.get("checks") or {},
            "addSignalSetup":add_diag.get("setup15"),
            "addSignalTrigger":add_diag.get("trigger5")
        }
    return result

def snapshot(worker,quotes):
    state=load()
    control=live_control.read()
    sizing=live_settings.read()
    controls=read_control()
    held=list(state["live_positions"].values())
    positions=[position_view(t,quotes,bot.TAKER_FEE) for t in held]
    from wallet_view import public_wallet
    return {"app":"zl-futures-bot-v1","mode":"live","liveTradingEnabled":control["enabled"],
      "liveControl":control,"control":controls,"liveSizing":sizing,"workerRunning":worker["running"],"workerError":worker["error"],
      "configuredSymbols":list(SYMBOLS),"positions":held,
      "positionDetails":[x for x in positions if x is not None],
      "addEntryMonitor":add_entry_monitor_snapshot(state,quotes,sizing.get("margin_usdc"),controls.get("leverage",30)),
      "addEntryHistory":list(state.get("add_entry_history") or [])[-30:],
      "tpEntryBlocks":{},"tpPolicyVersion":TP_POLICY_VERSION,
      "latestPrices":quotes,"marketStream":market_stream_status(),"futuresWallet":public_wallet(worker.get("wallet")),
      "preflight":worker.get("preflight"),
      "exchangeAccess":("已认证连接" if (worker.get("preflight") or {}).get("authenticated") else
                        "访问受限" if (worker.get("preflight") or {}).get("blocker") in ("exchange_cooldown","exchange_access_denied") else "未验证"),
      "halted":state["halt"],
      "haltReason":state.get("halt_reason"),
      "pendingOrderUncertain":bool(state["pending"]),
      "liveSignal":state.get("last_scan",{}),
      "history":[{"symbol":r["symbol"],"at":r["at"],"reason":r["reason"]} for r in state["history"][-15:]],
      "strategy":STRATEGY_VERSION,
      "strategyVersion":STRATEGY_VERSION,
      "leverageConfigured":30,"riskPerTradePercent":None if MANUAL_EXIT_MODE else 25.0,
      "dailyStopLosses":int(state.get("daily_stop_losses",0)),
      "dailyStopLossLimit":None if MANUAL_EXIT_MODE else 10,
      "exitMode":"TP_ONLY_NO_SL",
      "newEntryExitMode":"TP_ONLY_NO_SL",
      "existingPositionExitMode":"TP_ONLY_NO_SL",
      "perSymbolPositionLimit":6,"perDirectionPositionLimit":3,
      "maxEntriesPerDirection":MAX_ENTRIES_PER_DIRECTION,
      "secondEntryDistancePct":SECOND_ENTRY_DISTANCE_PCT,
      "thirdEntryDistancePct":THIRD_ENTRY_DISTANCE_PCT,
      "addEntryDistanceRuleVersion":ADD_ENTRY_RULE_VERSION,
      "addEntryMarginRuleVersion":ADD_ENTRY_MARGIN_RULE_VERSION,
      "secondEntryMarginMultiplier":SECOND_ENTRY_MARGIN_MULTIPLIER,
      "thirdEntryMarginMultiplier":THIRD_ENTRY_MARGIN_MULTIPLIER,
      "requiredPositionMode":"HEDGE","positionMode":"HEDGE" if HEDGE_MODE else "ONE_WAY",
      "marginMode":"CROSSED","postCloseCooldownSeconds":0,
      "note":"Real trading: exchange fills and protection are authoritative; displayed PnL is estimated."}

# Keep this exact source revision paired with the entry-only UI regression tests.

# Production recovery redeploy trigger 2026-12-23; no runtime behavior change.
