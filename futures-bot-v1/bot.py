#!/usr/bin/env python3
"""Isolated Binance USD(S)-M futures experiment. NOT a proven profitable strategy.
MODE=paper default. No external packages except requests.
Supports ONE-WAY and HEDGE position modes; Hedge orders must carry LONG/SHORT positionSide.
Requires independent account/portfolio and durable storage for live mode.
"""
import datetime as dt
from zoneinfo import ZoneInfo
import hashlib
import hmac
import json
import math
import os
import pathlib
import tempfile
import time
import uuid
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from urllib.parse import urlencode

import requests
from controls import read_control
from market_health import record as record_market_response, record_error as record_market_error
from symbol_config import ALLOWED_SYMBOLS, DEFAULT_SYMBOLS, margin_asset
from paper_portfolio import positions_for_display, migrate_paper_state, reserved_margin

def env_float(k, d):
    return float(os.getenv(k, d))

MODE = os.getenv("MODE", "paper").lower()
BASE_URL = os.getenv("BINANCE_BASE_URL", "https://fapi.binance.com").rstrip("/")
SYMBOLS = [s.strip().upper() for s in os.getenv("SYMBOLS", DEFAULT_SYMBOLS).split(",") if s.strip()]
LEVERAGE = 30
RISK_FRACTION = 0.25
MARGIN_FRACTION = 1.0
PAPER_BALANCE = env_float("PAPER_BALANCE", "200")
TAKER_FEE = env_float("PAPER_TAKER_FEE", ".0005")
PAPER_SLIPPAGE = env_float("PAPER_SLIPPAGE", ".0002")
LOOP_SECONDS = max(20, int(os.getenv("LOOP_SECONDS", "20")))
STATE_FILE = pathlib.Path(os.getenv("STATE_FILE", "./futures-state.json"))
KILL_FILE = pathlib.Path(os.getenv("KILL_FILE", "./KILL"))
TIMEOUT = 8
# Exchange cooldown must persist across Render restarts (via environment configuration).
BINANCE_RETRY_NOT_BEFORE_UTC = os.getenv("BINANCE_RETRY_NOT_BEFORE_UTC", "").strip()

def seconds_until_binance_retry():
    if not BINANCE_RETRY_NOT_BEFORE_UTC:
        return 0
    t=dt.datetime.fromisoformat(BINANCE_RETRY_NOT_BEFORE_UTC.replace("Z","+00:00"))
    if not t.tzinfo:
        raise ValueError("BINANCE_RETRY_NOT_BEFORE_UTC needs a timezone")
    return max(0,int((t-dt.datetime.now(dt.timezone.utc)).total_seconds()))

assert MODE in ("paper", "live"), "Invalid futures mode"
assert 1 <= LEVERAGE <= 30, "This bot caps leverage at 30x"
assert 0 < RISK_FRACTION <= 1.0 and MARGIN_FRACTION == 1.0
assert SYMBOLS and len(SYMBOLS)==len(set(SYMBOLS)) and set(SYMBOLS).issubset(ALLOWED_SYMBOLS)
assert BASE_URL in ("https://fapi.binance.com", "https://testnet.binancefuture.com")
if MODE == "live":
    assert os.getenv("ALLOW_REAL_TRADING") == "I_ACCEPT_REAL_TRADING"
    assert os.getenv("BINANCE_API_KEY") and os.getenv("BINANCE_API_SECRET")
    assert os.getenv("DURABLE_STORAGE_CONFIRMED") == "YES", "Live mode needs verified durable storage (not Render free local disk)"
    assert STATE_FILE.is_absolute(), "Use STATE_FILE on a persistent volume in live mode"

def log(event, **kwargs):
    print(json.dumps({"at":dt.datetime.now(dt.timezone.utc).isoformat(),
                      "event":event, **kwargs}, ensure_ascii=False), flush=True)

def save(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    p = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    with p.open("w") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p, STATE_FILE)

def load():
    if not STATE_FILE.exists():
        return {"balance":PAPER_BALANCE, "day":None, "day_start":PAPER_BALANCE,
                "trade":None, "pending":None, "halt":False,
                "last_signal":None, "last_exit":0, "history":[],
                "day":dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),"daily_stop_losses":0}
    return json.loads(STATE_FILE.read_text())

class API:
    def __init__(self):
        self.session=requests.Session()
        self.session.headers.update({"User-Agent":"ZLFuturesExperiment/1.0"})
        self.key=os.getenv("BINANCE_API_KEY", "")
        self.secret=os.getenv("BINANCE_API_SECRET", "")
        self.offset=0
        self.candle_sources={}
    def call(self, method, path, params=None, signed=False):
        remaining=seconds_until_binance_retry()
        if remaining>0:
            raise RuntimeError(
                f"Binance requested IP cooldown; no outbound request before "
                f"{BINANCE_RETRY_NOT_BEFORE_UTC} ({remaining}s remaining)")
        params=dict(params or {})
        if signed:
            if not (self.key and self.secret):
                raise RuntimeError("Missing Binance API credentials")
            params["timestamp"]=int(time.time()*1000)+self.offset
            params["recvWindow"]=5000
            query=urlencode(params)
            params["signature"]=hmac.new(self.secret.encode(), query.encode(), hashlib.sha256).hexdigest()
        headers={"X-MBX-APIKEY":self.key} if signed else {}
        market_request=(not signed and bool(params.get("symbol")) and path in ("/fapi/v1/klines","/fapi/v1/premiumIndex"))
        try:
            r=self.session.request(method,BASE_URL+path,params=params if method=="GET" else None,
                                   data=params if method!="GET" else None,
                                   headers=headers,timeout=TIMEOUT)
        except requests.RequestException:
            if market_request:
                record_market_error("network")
            raise
        if r.status_code in (418, 429, 451):
            if market_request:
                record_market_error(r.status_code)
            # Fail closed: 418 may indicate an IP ban. NEVER poll repeatedly or rotate egress.
            retry_after=str(r.headers.get("Retry-After", "unknown"))[:40]
            raise RuntimeError(f"Exchange refused request HTTP {r.status_code}; Retry-After={retry_after}; no retry/no bypass")
        if not r.ok:
            if market_request:
                record_market_error(r.status_code)
            raise RuntimeError(f"Exchange request {method} {path} failed HTTP {r.status_code}: {r.text[:250]}")
        payload=r.json()
        if market_request:
            if not record_market_response(path,params,payload):
                record_market_error("stale_payload")
        return payload
    def server_time(self):
        self.offset=int(self.call("GET","/fapi/v1/time")["serverTime"])-int(time.time()*1000)
    def positions(self):
        return [p for p in self.call("GET","/fapi/v3/positionRisk",signed=True)
                if abs(float(p["positionAmt"]))>0.000000001]
    def balances(self):
        """Read each settlement wallet; USDC contracts do not use the USDT wallet."""
        rows=self.call("GET","/fapi/v3/balance",signed=True)
        available={row["asset"]:float(row["balance"]) for row in rows if row.get("asset") in ("USDT","USDC")}
        return {asset:available.get(asset,0.) for asset in ("USDT","USDC")}
    def balance(self, asset="USDT"):
        if asset not in ("USDT","USDC"):
            raise ValueError("Unsupported margin asset")
        return self.balances()[asset]
    def mark(self,symbol):
        # Prefer a fresh read-only WebSocket mark; fall back to the existing REST endpoint.
        stream=getattr(self,"market_stream",None)
        if stream and symbol=="BTCUSDC":
            quote=stream.latest_mark(max_age=3.0)
            if quote is not None:
                return float(quote)
        return float(self.call("GET","/fapi/v1/premiumIndex",{"symbol":symbol})["markPrice"])
    def candles(self,symbol,interval,limit=160):
        stream=getattr(self,"market_stream",None)
        if stream and symbol=="BTCUSDC":
            cached=stream.get_klines(interval,limit)
            if cached is not None:
                self.candle_sources[interval]="websocket"
                return cached
        request_started=time.monotonic()
        rows=self.call("GET","/fapi/v1/klines",{"symbol":symbol,"interval":interval,"limit":limit})
        self.candle_sources[interval]="rest_fallback"
        if stream and symbol=="BTCUSDC":
            stream.seed_klines(interval,rows,before_monotonic=request_started)
        return rows
    def info(self):
        data=self.call("GET","/fapi/v1/exchangeInfo")
        return {x["symbol"]:x for x in data["symbols"] if x["symbol"] in SYMBOLS}
    def algo_open(self,symbol):
        return self.call("GET","/fapi/v1/openAlgoOrders",{"symbol":symbol},signed=True)

def ema(values, n):
    avg=sum(values[:n])/n
    alpha=2/(n+1)
    for v in values[n:]:
        avg=alpha*v+(1-alpha)*avg
    return avg

def atr(klines, n=14):
    closes=[float(x[4]) for x in klines]
    trs=[]
    for i in range(1,len(klines)):
        high=float(klines[i][2]); low=float(klines[i][3])
        trs.append(max(high-low,abs(high-closes[i-1]),abs(low-closes[i-1])))
    return sum(trs[-n:])/n

def quantity_for(balance, price, distance, sym_info, risk_fraction=None, margin_fraction=None, leverage=None, cost_rate=0.0):
    if balance<=0 or price<=0 or distance<=0 or cost_rate<0:
        return 0.
    # Estimated round-trip commissions and slippage count against the risk budget.
    effective_distance=distance+price*cost_rate
    risk_notional=balance*(RISK_FRACTION if risk_fraction is None else risk_fraction)*price/effective_distance
    max_margin_notional=balance*(MARGIN_FRACTION if margin_fraction is None else margin_fraction)*(LEVERAGE if leverage is None else leverage)
    desired=min(risk_notional,max_margin_notional)
    filters={x["filterType"]:x for x in sym_info["filters"]}
    lot=filters.get("MARKET_LOT_SIZE") or filters["LOT_SIZE"]
    step=Decimal(str(lot["stepSize"]))
    if step<=0:
        lot=filters["LOT_SIZE"]; step=Decimal(str(lot["stepSize"]))
    q=(Decimal(str(desired/price))/step).to_integral_value(rounding=ROUND_DOWN)*step
    quantity=float(q)
    min_qty=float(lot["minQty"])
    notional_filter=filters.get("MIN_NOTIONAL", {})
    minimum=float(notional_filter.get("notional",0))
    if quantity<min_qty or quantity*price<minimum:
        return 0.
    if quantity>float(lot["maxQty"]):
        return 0.
    return quantity

def price_tick(price, info):
    filters={x["filterType"]:x for x in info["filters"]}
    tick=Decimal(str(filters["PRICE_FILTER"]["tickSize"]))
    q=(Decimal(str(price))/tick).to_integral_value(rounding=ROUND_HALF_UP)*tick
    return format(q,"f")

def stop_price(side, price, leverage=30, loss_fraction=0.25):
    """Stop when gross loss reaches 25% of the margin allocated to this position."""
    if price<=0 or leverage<=0 or not 0<loss_fraction<1:
        raise ValueError("Invalid full-margin stop parameters")
    move=price*loss_fraction/leverage
    return price-move if side=="BUY" else price+move

def full_margin_risk_distance(price, leverage=30, loss_fraction=0.25):
    if price<=0 or leverage<=0 or not 0<loss_fraction<1:
        raise ValueError("Invalid full-margin sizing parameters")
    return price*loss_fraction/leverage

def paper_price(api, symbol):
    return api.mark(symbol)

def pnl(trade, exit_price):
    direction=1 if trade["side"]=="BUY" else -1
    cost_rate=TAKER_FEE+float(trade.get("slippage_rate",0.0))
    return ((exit_price-trade["entry"])*trade["qty"]*direction
            - (exit_price+trade["entry"])*trade["qty"]*cost_rate)

def reconcile(api,state):
    if MODE=="paper":
        # Every simulated symbol has its own stop/take-profit and settlement.
        # A missing or restricted exchange quote never fabricates an exit.
        for symbol,trade in list(positions_for_display(state).items()):
            mark=paper_price(api,symbol)
            hit_stop=mark<=trade["stop"] if trade["side"]=="BUY" else mark>=trade["stop"]
            hit_tp=mark>=trade["tp"] if trade["side"]=="BUY" else mark<=trade["tp"]
            if hit_stop or hit_tp:
                result=pnl(trade,mark)
                state["balance"]+=result
                state["history"].append({"trade":trade,"exit":mark,"net":result,
                    "reason":"STOP" if hit_stop else "TAKE_PROFIT","at":int(time.time())})
                state["history"]=state["history"][-500:]
                today=dt.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
                if state.get("day")!=today:
                    state["day"]=today
                    state["daily_stop_losses"]=0
                if hit_stop:
                    state["daily_stop_losses"]=int(state.get("daily_stop_losses",0))+1
                else:
                    state["daily_stop_losses"]=0
                    if state["daily_stop_losses"]>=10:
                        state["halt"]=True
                        state["halt_reason"]="daily_ten_consecutive_losses"
                        log("ten_consecutive_daily_losses_halt",symbol=symbol,day=today)
                state["paper_positions"].pop(symbol)
                state["last_exit"]=time.time()  # informational only; no paper cooldown
                save(state)
                log("paper_closed",symbol=symbol,net=round(result,4),balance=round(state["balance"],4))
        return
    trade=state.get("trade")
    positions=api.positions()
    bot_positions=[p for p in positions if p["symbol"] in SYMBOLS]
    if trade:
        positions_for_trade=[p for p in bot_positions if p["symbol"]==trade["symbol"]]
        if not positions_for_trade:
            # Cleanup only the protective orders whose IDs this bot persisted.
            for algo_id in trade.get("algo_ids",[]):
                try: api.call("DELETE","/fapi/v1/algoOrder",{"symbol":trade["symbol"],"algoId":algo_id},signed=True)
                except Exception as e: 
                    state["halt"]=True
                    log("cancel_protection_failed",error=str(e))
                    save(state)
                    return
            log("position_flat_external_or_exit",symbol=trade["symbol"])
            state["trade"]=None
            state["last_exit"]=time.time()
            save(state)
            return
        open_ids={str(x["algoId"]) for x in api.algo_open(trade["symbol"])}
        if str(trade["algo_ids"][0]) not in open_ids:
            state["halt"]=True
            save(state)
            log("STOP_MISSING_EMERGENCY",symbol=trade["symbol"])
            flatten(api,positions_for_trade[0])
            return
    elif bot_positions:
        # Never take ownership of any manual or pre-existing positions.
        state["halt"]=True
        save(state)
        log("foreign_position_detected_halt",symbols=[x["symbol"] for x in bot_positions])

def flatten(api,p):
    amount=float(p["positionAmt"])
    if amount==0:
        return
    # Emergency close only; never retries automatically on timeout.
    api.call("POST","/fapi/v1/order",{
        "symbol":p["symbol"],"side":"SELL" if amount>0 else "BUY",
        "type":"MARKET","quantity":str(abs(amount)),"reduceOnly":"true",
        "newClientOrderId":"ZL_EM_"+uuid.uuid4().hex[:20]},signed=True)
    log("emergency_flatten_submitted",symbol=p["symbol"])

def paper_enter(api,state,s,quantity,leverage=None):
    sym=s["symbol"]
    if sym in positions_for_display(state):
        raise RuntimeError("Paper position already open for "+sym)
    price=paper_price(api,sym)
    lev=LEVERAGE if leverage is None else leverage
    sl=stop_price(s["side"],price,lev,0.25)
    tp=float(s["tp"])
    state["paper_positions"][sym]={"symbol":sym,"side":s["side"],"qty":quantity,"entry":price,
                    "stop":sl,"tp":tp,"at":int(time.time()),"paper":True,
                    "leverage":lev,"margin_reserved":round(quantity*price/lev,8),
                    "slippage_rate":PAPER_SLIPPAGE,"strategy":s.get("setup","BTCUSDC_USER_STRATEGY_V1"),
                    "setupId":s.get("setup_id"),"strategyVersion":s.get("strategy_version","BTCUSDC_USER_STRATEGY_V1"),
                    "candleClose":s.get("candle_close"),"indicatorSnapshot":s.get("snapshot",{}),"targetR":None}
    save(state)
    log("paper_open",symbol=sym,side=s["side"],qty=quantity,entry=price,stop=sl,tp=tp,
        strategy=s.get("setup","MTF_TREND_PULLBACK_V1"),setupId=s.get("setup_id"))

def live_enter(api,state,s,quantity,info):
    symbol=s["symbol"]
    # Reject hedge mode: reduceOnly and closePosition assumptions need one-way.
    dual=api.call("GET","/fapi/v1/positionSide/dual",signed=True)
    if dual["dualSidePosition"] is True or dual["dualSidePosition"]=="true":
        raise RuntimeError("Hedge Mode detected; refusing live entry")
    if api.positions():
        raise RuntimeError("Open account position detected; refusing live entry")
    api.call("POST","/fapi/v1/leverage",{"symbol":symbol,"leverage":LEVERAGE},signed=True)
    try:
        api.call("POST","/fapi/v1/marginType",{"symbol":symbol,"marginType":"ISOLATED"},signed=True)
    except RuntimeError as e:
        if '"code":-4046' not in str(e) and '"code": -4046' not in str(e):
            raise
    # Persist intent before sending irreversible order.
    client_id="ZL_"+uuid.uuid4().hex[:25]
    state["pending"]={"symbol":symbol,"client_id":client_id,"at":int(time.time())}
    save(state)
    try:
        api.call("POST","/fapi/v1/order",{
            "symbol":symbol,"side":s["side"],"type":"MARKET","quantity":str(quantity),
            "newClientOrderId":client_id,"newOrderRespType":"RESULT"},signed=True)
    except Exception:
        state["halt"]=True; save(state)
        raise RuntimeError("Entry uncertain, HALTED. Verify exchange orders manually; NEVER blind-retry")
    found=[p for p in api.positions() if p["symbol"]==symbol]
    if not found:
        state["halt"]=True;save(state)
        raise RuntimeError("No confirmed position after entry, HALTED")
    p=found[0]
    entry=float(p["entryPrice"]); qty=abs(float(p["positionAmt"]))
    sl=stop_price(s["side"],entry,LEVERAGE,0.25)
    tp=float(s["tp"])
    close_side="SELL" if s["side"]=="BUY" else "BUY"
    try:
        stop=api.call("POST","/fapi/v1/algoOrder",{
            "algoType":"CONDITIONAL","symbol":symbol,"side":close_side,
            "type":"STOP_MARKET","triggerPrice":price_tick(sl,info),
            "closePosition":"true","workingType":"MARK_PRICE",
            "clientAlgoId":"ZLS_"+uuid.uuid4().hex[:22]},signed=True)
    except Exception as e:
        state["halt"]=True;save(state)
        log("no_exchange_stop_emergency_flatten",error=str(e))
        flatten(api,p)
        raise RuntimeError("STOP failed; emergency close submitted, HALTED")
    state["trade"]={"symbol":symbol,"side":s["side"],"qty":qty,"entry":entry,
          "stop":sl,"tp":tp,"algo_ids":[stop["algoId"]],"at":int(time.time()),"paper":False}
    state["pending"]=None
    save(state)
    try:
        tp_order=api.call("POST","/fapi/v1/algoOrder",{
            "algoType":"CONDITIONAL","symbol":symbol,"side":close_side,
            "type":"TAKE_PROFIT_MARKET","triggerPrice":price_tick(tp,info),
            "closePosition":"true","workingType":"MARK_PRICE",
            "clientAlgoId":"ZLT_"+uuid.uuid4().hex[:22]},signed=True)
        state["trade"]["algo_ids"].append(tp_order["algoId"])
        save(state)
    except Exception as e:
        state["halt"]=True;save(state)
        log("take_profit_failed_halt_stop_remains",error=str(e))
    log("live_open_with_stop",symbol=symbol,side=s["side"],qty=qty,entry=entry,stop=sl,tp=tp)

def tick(api,state):
    migrate_paper_state(state,save)
    if state.get("pending"):
        state["halt"]=True
        save(state)
        log("pending_entry_manual_reconciliation_required",pending=state["pending"])
        return
    if KILL_FILE.exists():
        state["halt"]=True
        save(state)
        log("kill_file_detected_halt")
    today=dt.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    if state.get("day")!=today:
        state["day"]=today
        state["daily_stop_losses"]=0
        if state.get("halt_reason")=="daily_ten_consecutive_losses":
            state["halt"]=False
            state.pop("halt_reason",None)
        save(state)
    reconcile(api,state)
    if int(state.get("daily_stop_losses",0))>=10:
        state["halt"]=True
        state["halt_reason"]="daily_ten_consecutive_losses"
        save(state)
    if state.get("halt") or KILL_FILE.exists():
        return

    control=read_control()
    if not control["entry_enabled"] or control["emergency_stop"]:
        return

    symbol="BTCUSDC"
    if symbol in positions_for_display(state):
        return
    contract=api.info().get(symbol)
    if (not contract or contract.get("status")!="TRADING"
        or contract.get("contractType")!="PERPETUAL"
        or contract.get("marginAsset")!="USDC"):
        log("symbol_unavailable_or_margin_mismatch",symbol=symbol)
        return

    from mtf_strategy import signal as user_strategy, execution_levels as validate_execution_levels
    s=user_strategy(api.candles(symbol,"4h",250),api.candles(symbol,"1h",100),
                    api.candles(symbol,"15m",100))
    if not s:
        return
    signal_key=f'{symbol}-{s["candle_close"]}'
    if state["last_signals"].get(symbol)==signal_key:
        return
    current=api.mark(symbol)
    paper_levels=validate_execution_levels(s["side"],current,s["tp"],30,0.25)
    if not paper_levels["valid"]:
        log("paper_entry_blocked_by_execution_level_recheck",symbol=symbol,reason=paper_levels["reason"],
            target=s["tp"],price=current,rewardRisk=paper_levels.get("rewardRisk"))
        return
    s["stop"]=paper_levels["stop"]
    s["distance"]=paper_levels["riskDistance"]
    s["reward_risk"]=paper_levels["rewardRisk"]
    wallet=float(state["balance"])
    free_margin=max(0.0,wallet-reserved_margin(positions_for_display(state),LEVERAGE))
    margin_fraction=min(1.0,free_margin/wallet) if wallet>0 else 0.0
    risk_distance=full_margin_risk_distance(current,30,0.25)
    quantity=quantity_for(wallet,current,risk_distance,contract,
                          risk_fraction=0.25,margin_fraction=margin_fraction,
                          leverage=30,cost_rate=0.0)
    if quantity<=0:
        log("skip_below_minimum_order",symbol=symbol)
        return
    paper_enter(api,state,s,quantity,leverage=30)
    state["last_signals"][symbol]=signal_key
    save(state)

def main():
    api=API()
    from market_stream import MarketStream
    market_stream=MarketStream()
    api.market_stream=market_stream
    market_stream.start()
    log("market_stream_started",provider="Binance USD-M WebSocket",
        subscriptions=["dedicated:markPrice@1s","aggTrade","kline_1m","kline_5m","kline_15m","kline_30m"])
    state=load()
    remaining=seconds_until_binance_retry()
    if remaining>0:
        log("exchange_cooldown_active",notBefore=BINANCE_RETRY_NOT_BEFORE_UTC,remainingSeconds=remaining)
        raise RuntimeError(f"Exchange ban/cooldown until {BINANCE_RETRY_NOT_BEFORE_UTC}")
    api.server_time()
    log("started",mode=MODE,symbols=SYMBOLS,leverage=LEVERAGE,real_trading=MODE=="live")
    if MODE=="live":
        from recovery import reconstruct_owned_position, ManualReviewRequired
        # Exchange-side read-only reconciliation; no automatic trading resumed
        # if the local ledger is missing, ambiguous or a position was recovered.
        positions=api.positions()
        algos=[]
        for symbol in SYMBOLS:
            algos.extend(api.algo_open(symbol))
        try:
            snapshot=reconstruct_owned_position(positions,algos,SYMBOLS)
            if snapshot:
                state["trade"]=snapshot
                state["halt"]=True
                save(state)
                log("live_position_recovered_halted",symbol=snapshot["symbol"],
                    protectionCount=len(snapshot["algo_ids"]))
                raise RuntimeError("Open position recovered from exchange; entries halted until manual inspection")
            if state.get("pending"):
                state["halt"]=True
                save(state)
                raise RuntimeError("Unresolved entry intent despite no visible position; manual reconciliation")
            if state.get("trade"):
                state["trade"]=None
                state["halt"]=True
                save(state)
                raise RuntimeError("Local position missing on exchange; halt and reconcile fills before proceeding")
            if not STATE_FILE.exists():
                state["halt"]=True
                save(state)
                raise RuntimeError("No durable position journal; halt and review before any live trading")
            if state.get("halt"):
                raise RuntimeError("Persistent trading halt is enabled")
        except ManualReviewRequired as e:
            state["halt"]=True
            save(state)
            log("live_position_snapshot_unsafe_halt",reason=str(e))
            raise RuntimeError("Exchange-side position reconciliation failed; no entries permitted")
    while True:
        try:
            tick(api,state)
        except Exception as e:
            msg=str(e)
            log("cycle_error",error=msg)
            if any(f"HTTP {code}" in msg for code in (418,429,451)):
                # Stop *all* further API calls on denied/banned egress, even in paper mode.
                state["halt"]=True
                save(state)
                log("exchange_access_blocked_engine_stopped",error=msg)
                raise RuntimeError(msg)
            if MODE=="live":
                # Never continue trading after an uncertain error.
                state["halt"]=True
                save(state)
                raise RuntimeError(f"Live engine halted: {msg}")
            time.sleep(LOOP_SECONDS)
        else:
            # Always enforce pacing after a successful cycle. Previously this
            # branch looped immediately and could flood public Binance endpoints.
            time.sleep(LOOP_SECONDS)

if __name__=="__main__":
    main()
