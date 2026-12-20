"""BTCUSDC V3.6: trend continuation, EMA pullback and confirmed sweep reversals."""
import time

STRATEGY_VERSION = "BTCUSDC_SWING_V3_6_TREND_PULLBACK_15M_5M_CONFIRM_TP_PCT_FLOOR"
TP_STRUCTURE_LOOKBACK_1H = 12
RECENT_PULLBACK_LOOKBACK_1H = 4
PULLBACK_TOUCH_ATR = 0.75


def _ema(values, period):
    if len(values) < period: return None
    value=sum(values[:period])/period
    alpha=2.0/(period+1.0)
    for x in values[period:]: value=alpha*x+(1-alpha)*value
    return value


def _series(rows): return [float(r[4]) for r in rows]


def _atr(rows, period=14):
    if len(rows)<period+1:return None
    trs=[]; prev=float(rows[0][4])
    for r in rows[1:]:
        hi,lo=float(r[2]),float(r[3])
        trs.append(max(hi-lo,abs(hi-prev),abs(lo-prev)));prev=float(r[4])
    return sum(trs[-period:])/period


def _closed_klines(rows, now_ms):
    closed=[];forming=0
    for r in rows or []:
        try: close_time=int(r[6])
        except (IndexError,TypeError,ValueError): forming+=1;continue
        if close_time<int(now_ms):closed.append(r)
        else:forming+=1
    return closed,forming


def _trend_direction(rows, fast=50, slow=200):
    c=_series(rows); f=_ema(c,fast); s=_ema(c,slow); old=_ema(c[:-3],slow)
    if f is None or s is None or old is None:return None,f,s
    if f>s and c[-1]>f and s>old:return "BUY",f,s
    if f<s and c[-1]<f and s<old:return "SELL",f,s
    return None,f,s


def _structural_target_1h(rows,side,entry,lookback=TP_STRUCTURE_LOOKBACK_1H):
    """Return the nearest confirmed 1h swing level in the profitable direction.

    A pivot needs two closed candles on each side. This excludes a fresh,
    unconfirmed wick at the edge of the lookback window and ordinary candles
    that are not local swing points.
    """
    sample=rows[-lookback:]
    if len(sample)<5:return None
    entry=float(entry)
    highs=[float(r[2]) for r in sample]
    lows=[float(r[3]) for r in sample]
    levels=[]
    for i in range(2,len(sample)-2):
        if side=="BUY":
            level=highs[i]
            if (level>entry and level>=max(highs[i-2:i]) and
                    level>max(highs[i+1:i+3])):
                levels.append(level)
        elif side=="SELL":
            level=lows[i]
            if (level<entry and level<=min(lows[i-2:i]) and
                    level<min(lows[i+1:i+3])):
                levels.append(level)
        else:
            return None
    if side=="BUY":return min(levels) if levels else None
    if side=="SELL":return max(levels) if levels else None
    return None


def execution_levels(side,entry,target,leverage=30.0,loss_fraction=0.25):
    entry=float(entry);target=float(target)
    if entry<=0 or leverage<=0 or not 0<loss_fraction<1:return {"valid":False}
    risk=entry*loss_fraction/leverage
    stop=entry-risk if side=="BUY" else entry+risk
    reward=target-entry if side=="BUY" else entry-target
    if reward<=0:return {"valid":False,"stop":stop}
    return {"valid":True,"stop":stop,"riskDistance":risk,"rewardDistance":reward,"rewardRisk":reward/risk}


def _evaluate(c4h,c1h,c15,c5=None):
    counts={"4h":len(c4h),"1h":len(c1h),"15m":len(c15)}
    mins={"4h":205,"1h":55,"15m":25}
    if c5 is not None:
        counts["5m"]=len(c5); mins["5m"]=26
    missing=[f"{k}数据不足（{counts[k]}/{mins[k]}根K线）" for k in mins if counts[k]<mins[k]]
    if missing:
        checks={"4小时主趋势":f"数据不足：{counts['4h']}/{mins['4h']}根" if counts['4h']<mins['4h'] else "等待计算",
                "1小时回调":"等待有效K线数据（非必需条件）","1小时趋势背景":"等待有效K线数据",
                "15分钟入场形态":"等待有效K线数据",
                **({"5分钟辅助确认":"数据不足：至少需要26根已收盘5分钟K线"} if c5 is not None and len(c5)<26 else {}),
                "1小时结构止盈":"不作为开仓硬性条件；成交后优先使用1小时结构位，无有效结构位时按名义价值0.7%净利润底线计算"}
        return {"checks":checks,"side":None,"setup":None,"setup15":None,"signal":None,
                "data_error":"；".join(missing),"target":None}
    price=float(c15[-1][4])
    trend,e50,e200=_trend_direction(c4h)
    c1=_series(c1h);e20=_ema(c1,20);e50_1=_ema(c1,50);atr1=_atr(c1h)
    cl1=float(c1h[-1][4])
    pull=False;pull_setup=None
    recent=c1h[-RECENT_PULLBACK_LOOKBACK_1H:]
    if trend and atr1 and e20 is not None and e50_1 is not None and len(recent)==RECENT_PULLBACK_LOOKBACK_1H:
        if trend=="BUY":
            touched=any(float(r[3])<=e20+PULLBACK_TOUCH_ATR*atr1 and float(r[3])>=e50_1-0.50*atr1 for r in recent)
            pull=touched and cl1>e20
            pull_setup="1H_RECENT_TREND_PULLBACK_RECLAIM" if pull else None
            hourly_context=cl1>=e20-1.25*atr1 and e20>=e50_1-0.75*atr1
        else:
            touched=any(float(r[2])>=e20-PULLBACK_TOUCH_ATR*atr1 and float(r[2])<=e50_1+0.50*atr1 for r in recent)
            pull=touched and cl1<e20
            pull_setup="1H_RECENT_TREND_PULLBACK_REJECT" if pull else None
            hourly_context=cl1<=e20+1.25*atr1 and e20<=e50_1+0.75*atr1
    else:
        hourly_context=False
    setup=pull_setup or ("1H_TREND_CONTINUATION_CONTEXT" if hourly_context else None)

    c15c=_series(c15);e9=_ema(c15c,9);e20_15=_ema(c15c,20);atr15=_atr(c15)
    op15=float(c15[-1][1]);hi15=float(c15[-1][2]);lo15=float(c15[-1][3])
    cl15=float(c15[-1][4]);prev15=float(c15[-2][4])
    prev15_high=max(float(r[2]) for r in c15[-6:-1])
    prev15_low=min(float(r[3]) for r in c15[-6:-1])
    if trend=="BUY":
        continuation=bool(e20_15 is not None and cl15>e20_15 and cl15>op15 and cl15>=prev15)
        reclaim=bool(atr15 and e9 is not None and lo15<=e9+0.40*atr15 and cl15>e9 and cl15>op15)
        breakout=bool(cl15>prev15_high and cl15>op15)
        confirm=continuation or reclaim or breakout
        setup15=("15M_PULLBACK_RECLAIM" if reclaim else "15M_STRUCTURE_BREAKOUT" if breakout else "15M_TREND_CONTINUATION" if continuation else None)
    elif trend=="SELL":
        continuation=bool(e20_15 is not None and cl15<e20_15 and cl15<op15 and cl15<=prev15)
        reject=bool(atr15 and e9 is not None and hi15>=e9-0.40*atr15 and cl15<e9 and cl15<op15)
        breakdown=bool(cl15<prev15_low and cl15<op15)
        confirm=continuation or reject or breakdown
        setup15=("15M_PULLBACK_REJECTION" if reject else "15M_STRUCTURE_BREAKDOWN" if breakdown else "15M_TREND_CONTINUATION" if continuation else None)
    else:
        confirm=False;setup15=None

    # V3.6 independent trend-pullback path: a 15m EMA20-zone retest/reclaim
    # can qualify without demanding a five-candle micro-breakout. ATR bounds
    # keep the touch local; the 5m close must still confirm direction.
    trend_pullback15=False
    trend_pullback_setup=None
    if trend and atr15 and e9 is not None and e20_15 is not None:
        if trend=="BUY":
            trend_pullback15=bool(
                lo15<=e20_15+0.20*atr15 and hi15>=e20_15-0.20*atr15 and
                cl15>e9 and cl15>op15 and cl15>=prev15
            )
            if trend_pullback15: trend_pullback_setup="15M_TREND_PULLBACK_RECLAIM"
        else:
            trend_pullback15=bool(
                hi15>=e20_15-0.20*atr15 and lo15<=e20_15+0.20*atr15 and
                cl15<e9 and cl15<op15 and cl15<=prev15
            )
            if trend_pullback15: trend_pullback_setup="15M_TREND_PULLBACK_REJECT"

    # Independent reversal channel: only active when the 4h trend is unclear.
    # Require a 15m liquidity sweep and close back inside the prior 5-candle range.
    reversal_side=None;reversal_setup=None
    if trend is None:
        if lo15<prev15_low and cl15>prev15_low and cl15>op15 and cl15>prev15:
            reversal_side="BUY";reversal_setup="15M_SWEEP_RECLAIM_REVERSAL"
        elif hi15>prev15_high and cl15<prev15_high and cl15<op15 and cl15<prev15:
            reversal_side="SELL";reversal_setup="15M_SWEEP_REJECTION_REVERSAL"

    e9_5=e20_5=None;trigger5=None;confirm5=True;countertrend5=False;trend_pullback_confirm5=False
    reversal_confirm5=False
    if c5 is not None:
        c5c=_series(c5);e9_5=_ema(c5c,9);e20_5=_ema(c5c,20)
        op5=float(c5[-1][1]);hi5=float(c5[-1][2]);lo5=float(c5[-1][3])
        cl5=float(c5[-1][4]);prev5=float(c5[-2][4])
        prior5_high=max(float(r[2]) for r in c5[-6:-1])
        prior5_low=min(float(r[3]) for r in c5[-6:-1])
        if trend=="BUY":
            countertrend5=bool(e9_5 is not None and e20_5 is not None and e9_5<e20_5 and cl5<e20_5 and cl5<op5 and cl5<prev5)
            trigger5="5M_COUNTERTREND_VETO" if countertrend5 else ("5M_SUPPORT" if e9_5 is not None and cl5>=e9_5 else "5M_NEUTRAL")
            trend_pullback_confirm5=bool(e9_5 is not None and cl5>=prev5 and cl5>e9_5 and (cl5>op5 or cl5>=prev5))
        elif trend=="SELL":
            countertrend5=bool(e9_5 is not None and e20_5 is not None and e9_5>e20_5 and cl5>e20_5 and cl5>op5 and cl5>prev5)
            trigger5="5M_COUNTERTREND_VETO" if countertrend5 else ("5M_SUPPORT" if e9_5 is not None and cl5<=e9_5 else "5M_NEUTRAL")
            trend_pullback_confirm5=bool(e9_5 is not None and cl5<=prev5 and cl5<e9_5 and (cl5<op5 or cl5<=prev5))
        elif reversal_side=="BUY":
            reversal_confirm5=bool(cl5>op5 and cl5>prev5 and cl5>prior5_high)
            trigger5="5M_REVERSAL_MICRO_BREAKOUT" if reversal_confirm5 else "5M_REVERSAL_WAIT_CONFIRM"
        elif reversal_side=="SELL":
            reversal_confirm5=bool(cl5<op5 and cl5<prev5 and cl5<prior5_low)
            trigger5="5M_REVERSAL_MICRO_BREAKDOWN" if reversal_confirm5 else "5M_REVERSAL_WAIT_CONFIRM"
        confirm5=not countertrend5 if trend else reversal_confirm5

    entry_side=trend or (reversal_side if reversal_confirm5 else None)
    entry_setup15=trend_pullback_setup or setup15 or (reversal_setup if entry_side and reversal_side else None)
    structure=_structural_target_1h(c1h,entry_side,price,TP_STRUCTURE_LOOKBACK_1H) if entry_side else None
    target_ok=structure is not None and ((trend=="BUY" and structure>price) or (trend=="SELL" and structure<price))
    checks={"4小时主趋势":"通过：4小时EMA50/EMA200及斜率确认"+("做多" if trend=="BUY" else "做空") if trend else "未满足：4小时主趋势不明确",
            "1小时回调":"通过："+str(pull_setup) if pull else "未触发（辅助信息，不是开仓必需条件）",
            "1小时趋势背景":"通过：方向背景在容差范围内" if hourly_context else "未满足：1小时背景明显偏离4小时方向",
            "15分钟入场形态":"通过："+str(trend_pullback_setup or setup15 or reversal_setup) if (confirm or trend_pullback15 or reversal_setup) else "未满足：等待趋势延续、EMA20回踩收复或扫流动性反转",
            **({"5分钟辅助确认":"否决：5分钟出现明确反向排列及反向动能" if countertrend5 else "通过：5分钟未出现强反向动能（辅助确认，不要求完整均线排列）"} if c5 is not None else {}),
            "1小时结构止盈":"结构位有效，成交后按真实持仓重算" if target_ok else "无有效结构位：允许入场，成交后按持仓名义价值0.7%净利润底线计算止盈"}
    candidate=None
    trend_pullback_candidate=bool(trend and hourly_context and trend_pullback15 and trend_pullback_confirm5 and not countertrend5)
    if (trend and hourly_context and confirm and confirm5) or trend_pullback_candidate or (reversal_side and reversal_confirm5):
        stamp=int(c15[-1][0]);timing_stamp=int(c5[-1][0]) if c5 is not None else None
        candidate={"symbol":"BTCUSDC","side":entry_side,"price":price,"tp":structure,
                   "targetStructure":structure,"candle_close":stamp,"timing_candle_open":timing_stamp,
                   "setup":("1H_TREND_PULLBACK_CONTEXT" if trend_pullback_candidate else setup or "15M_REVERSAL_WITHOUT_4H_DIRECTION"),"setup15":entry_setup15,"trigger5":("5M_TREND_PULLBACK_SOFT_CONFIRM" if trend_pullback_candidate else trigger5),
                   "setup_id":f"{STRATEGY_VERSION}-{trend}-{stamp}-{timing_stamp or 0}",
                   "strategy_version":STRATEGY_VERSION,
                   "snapshot":{"ema50_4h":e50,"ema200_4h":e200,"trend4h":trend,
                    "ema20_1h":e20,"ema50_1h":e50_1,"setup1h":setup,"setup15m":setup15,
                    "ema9_15m":e9,"ema20_15m":e20_15,"ema9_5m":e9_5,"ema20_5m":e20_5,
                    "entryTrigger15m":True,"entryTiming5m":c5 is not None,"entryPath":"TREND_PULLBACK" if trend_pullback_candidate else "TREND" if trend else "15M_SWEEP_REVERSAL",
                    "trigger5m":trigger5,"tpMode":"1H_STRUCTURE_OR_0_7PCT_NET_NOTIONAL_FLOOR",
                    "exitMode":"TP_ONLY_NO_SL"}}
        checks["开仓条件"]="通过：趋势回踩通道（15分钟EMA20回踩+5分钟轻量确认）" if trend_pullback_candidate else "通过：趋势通道条件满足" if trend else "通过：15分钟扫流动性反转结构及5分钟收盘突破确认"
    return {"checks":checks,"side":entry_side or trend,"setup":setup,"setup15":entry_setup15 or setup15,
            "signal":candidate,"target":structure,"structureTargetPrice":structure,
            "ema50_4h":e50,"ema200_4h":e200,"ema20_1h":e20,"ema50_1h":e50_1,
            "ema9_15m":e9,"ema20_15m":e20_15,"ema9_5m":e9_5,"ema20_5m":e20_5,
            "timingConfirmed5m":confirm5,"trigger5m":trigger5,"trendPullback15m":trend_pullback15,"trendPullbackConfirmed5m":trend_pullback_confirm5,"reversalSide":reversal_side,"reversalConfirmed5m":reversal_confirm5}



def add_signal_diagnose(c15,c5,side,now_ms=None):
    """V2 add signal: 15m structure is primary; 5m is a lightweight timing trigger.

    The closed 15m setup remains eligible throughout its normal handoff window,
    allowing a later 5m confirmation instead of requiring both patterns to peak
    on the same scan. A separate ATR/price-based chase limit rejects late fills.
    Distance eligibility remains a separate gate in live_engine.
    """
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    if side not in ("BUY","SELL"):
        return {"status":"WAIT","side":side,"reason":"无效方向","checks":{},"signal":None}
    a,_=_closed_klines(c15,now_ms)
    b,_=_closed_klines(c5,now_ms)
    checks={}
    if len(a)<25 or len(b)<26:
        checks["15分钟补仓形态"]="数据不足：至少需要25根已收盘15分钟K线" if len(a)<25 else "通过：K线数量充足"
        checks["5分钟补仓确认"]="数据不足：至少需要26根已收盘5分钟K线" if len(b)<26 else "通过：K线数量充足"
        return {"status":"WAIT","side":side,"reason":"；".join(v for v in checks.values() if not v.startswith("通过")),
                "checks":checks,"signal":None,"klineCount":{"15m":len(a),"5m":len(b)}}
    c15v=_series(a); e9=_ema(c15v,9); atr15=_atr(a)
    op15=float(a[-1][1]); hi15=float(a[-1][2]); lo15=float(a[-1][3])
    cl15=float(a[-1][4]); prev15=float(a[-2][4])
    prior_high=max(float(x[2]) for x in a[-6:-1])
    prior_low=min(float(x[3]) for x in a[-6:-1])
    if side=="BUY":
        reclaim15=bool(atr15 and e9 is not None and lo15<=e9+0.30*atr15 and cl15>e9 and cl15>op15)
        stabilize15=bool(cl15>op15 and cl15>=prev15 and e9 is not None and cl15>e9)
        break15=cl15>prior_high and cl15>op15
        setup15=("15M_ADD_RECLAIM" if reclaim15 else
                 "15M_ADD_STABILIZATION" if stabilize15 else
                 "15M_ADD_STRUCTURE_BREAK" if break15 else None)
    else:
        reject15=bool(atr15 and e9 is not None and hi15>=e9-0.30*atr15 and cl15<e9 and cl15<op15)
        stabilize15=bool(cl15<op15 and cl15<=prev15 and e9 is not None and cl15<e9)
        break15=cl15<prior_low and cl15<op15
        setup15=("15M_ADD_REJECTION" if reject15 else
                 "15M_ADD_STABILIZATION" if stabilize15 else
                 "15M_ADD_STRUCTURE_BREAK" if break15 else None)
    checks["15分钟补仓形态"]=("通过："+setup15) if setup15 else "未满足：等待持仓方向的15分钟止跌/止涨、均线收复/拒绝或局部结构突破"

    c5v=_series(b); e9_5=_ema(c5v,9); e20_5=_ema(c5v,20); atr5=_atr(b)
    op5=float(b[-1][1]); hi5=float(b[-1][2]); lo5=float(b[-1][3])
    cl5=float(b[-1][4]); prev5=float(b[-2][4])
    prior5_high=max(float(x[2]) for x in b[-6:-1])
    prior5_low=min(float(x[3]) for x in b[-6:-1])
    trigger5=None
    if side=="BUY":
        impulse=bool(e9_5 is not None and cl5>op5 and cl5>=prev5 and cl5>e9_5)
        reclaim=bool(atr5 and e20_5 is not None and e9_5 is not None and
                     lo5<=e20_5+0.30*atr5 and cl5>e9_5 and cl5>op5)
        breakout=bool(e9_5 is not None and cl5>prior5_high and cl5>e9_5 and cl5>op5)
        soft_confirm=bool(e9_5 is not None and cl5>=prev5 and cl5>e9_5)
        trigger5=("5M_ADD_EMA_CONTINUATION" if impulse else
                  "5M_ADD_EMA20_RECLAIM" if reclaim else
                  "5M_ADD_MICRO_BREAKOUT" if breakout else
                  "5M_ADD_EMA9_SOFT_CONFIRM" if soft_confirm else None)
    else:
        impulse=bool(e9_5 is not None and cl5<op5 and cl5<=prev5 and cl5<e9_5)
        reject=bool(atr5 and e20_5 is not None and e9_5 is not None and
                    hi5>=e20_5-0.30*atr5 and cl5<e9_5 and cl5<op5)
        breakdown=bool(e9_5 is not None and cl5<prior5_low and cl5<e9_5 and cl5<op5)
        soft_confirm=bool(e9_5 is not None and cl5<=prev5 and cl5<e9_5)
        trigger5=("5M_ADD_EMA_CONTINUATION" if impulse else
                  "5M_ADD_EMA20_REJECTION" if reject else
                  "5M_ADD_MICRO_BREAKDOWN" if breakdown else
                  "5M_ADD_EMA9_SOFT_CONFIRM" if soft_confirm else None)
    checks["5分钟补仓确认"]=("通过："+trigger5) if trigger5 else "未满足：等待5分钟EMA9同向确认、EMA20收复/拒绝或微观结构突破"
    # The 15m setup is evaluated on closed candles and may hand off to a later
    # closed 5m candle while it remains within the existing 15m freshness window.
    max_chase=max(float(atr5 or 0)*1.5,cl15*0.0010)
    checks["追价保护"]="通过：允许在15分钟结构有效期内等待5分钟确认；追价上限="+str(round(max_chase,4))+" USDC"
    candidate=None
    if setup15 and trigger5:
        stamp=int(a[-1][0]); timing=int(b[-1][0])
        candidate={"symbol":"BTCUSDC","side":side,"price":cl15,
                   "candle_close":stamp,"timing_candle_open":timing,
                   "setup":"INDEPENDENT_ADD_SIGNAL_V2","setup15":setup15,
                   "trigger5":trigger5,"entry_type":"ADD",
                   "max_chase_distance_usdc":round(max_chase,8),
                   "atr5_usdc":round(float(atr5 or 0),8),
                   "setup_id":f"BTCUSDC_ADD_V2-{side}-{stamp}-{timing}",
                   "strategy_version":"BTCUSDC_ADD_V2_15M_PRIMARY_5M_SOFT_CONFIRM"}
    unmet=[v for k,v in checks.items() if k!="追价保护" and not v.startswith("通过")]
    return {"status":"SIGNAL" if candidate else "WAIT","side":side,
            "reason":"15分钟主形态成立，5分钟轻量同向确认通过" if candidate else "；".join(unmet),
            "checks":checks,"signal":candidate,
            "klineCount":{"15m":len(a),"5m":len(b)},
            "candleOpenAt":{"15m":int(a[-1][0]),"5m":int(b[-1][0])},
            "setup15":setup15,"trigger5":trigger5,
            "handoffWindowMinutes":16,
            "maxChaseDistanceUSDC":round(max_chase,8),
            "atr5USDC":round(float(atr5 or 0),8)}

def add_signals(c15,c5,now_ms=None):
    """Return independent add-signal diagnostics for both position directions."""
    return {side:add_signal_diagnose(c15,c5,side,now_ms) for side in ("BUY","SELL")}

def signals(c4h,c1h,c15,c5=None,now_ms=None):
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    source=(c4h,c1h,c15) if c5 is None else (c4h,c1h,c15,c5)
    rows=[_closed_klines(x,now_ms)[0] for x in source]
    candidate=_evaluate(*rows).get("signal")
    return [candidate] if candidate else []


def signal(c4h,c1h,c15,c5=None,now_ms=None):
    found=signals(c4h,c1h,c15,c5,now_ms)
    return found[0] if found else None


def diagnose(c4h,c1h,c15,c5=None,now_ms=None):
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    source=(c4h,c1h,c15) if c5 is None else (c4h,c1h,c15,c5)
    raw=[list(x or []) for x in source]
    filtered=[_closed_klines(x,now_ms) for x in raw]
    a,b,c=[x[0] for x in filtered[:3]]
    d=filtered[3][0] if c5 is not None else None
    ev=_evaluate(a,b,c,d);checks=ev["checks"]
    counts={"4h":len(a),"1h":len(b),"15m":len(c)}
    closes={"4h":int(a[-1][6]) if a else None,"1h":int(b[-1][6]) if b else None,"15m":int(c[-1][6]) if c else None}
    if d is not None:
        counts["5m"]=len(d)
        closes["5m"]=int(d[-1][6]) if d else None
    ages={k:max(0,round((now_ms-v)/1000,1)) if v is not None else None for k,v in closes.items()}
    unmet=[f"{k}：{v}" for k,v in checks.items() if not v.startswith("通过")]
    reason="全部真实开仓条件通过，已形成候选信号" if ev.get("signal") else "；".join(unmet) if unmet else ev.get("data_error") or "等待有效入场条件"
    return {"status":"SIGNAL" if ev.get("signal") else "WAIT","strategyVersion":STRATEGY_VERSION,"reason":reason,"checks":checks,"signal":ev.get("signal"),
            "klineCount":counts,"formingKlinesExcluded":{k:x[1] for k,x in zip(("4h","1h","15m","5m")[:len(filtered)],filtered)},
            "candleCloseAt":closes,"candleAgeSeconds":ages,
            "requiredKlines":{"4h":205,"1h":55,"15m":25,**({"5m":26} if c5 is not None else {})},
            "side":ev.get("side"),"setup":ev.get("setup"),"targetPrice":ev.get("target"),
            "structureTargetPrice":ev.get("structureTargetPrice"),
            "estimatedTakeProfitPrice":None,"estimatedTakeProfitNetUSDC":None,
            "estimatedTakeProfitStatus":"等待按当前保证金和交易所精度估算",
            "entryModel":"V3_6_TREND_PLUS_EMA_PULLBACK_PLUS_15M_SWEEP_REVERSAL_5M_CONFIRM" if c5 is not None else "V3_6_TREND_PLUS_EMA_PULLBACK_PLUS_15M_SWEEP_REVERSAL",
            "bollingerModel":"NOT_USED_FOR_DIRECTION",
            "exitMode":"TP_ONLY_NO_SL","ema50_4h":ev.get("ema50_4h"),"ema200_4h":ev.get("ema200_4h"),
            "ema20_1h":ev.get("ema20_1h"),"ema50_1h":ev.get("ema50_1h"),
            "ema9_15m":ev.get("ema9_15m"),"ema20_15m":ev.get("ema20_15m"),
            "ema9_5m":ev.get("ema9_5m"),"ema20_5m":ev.get("ema20_5m"),
            "timingConfirmed5m":ev.get("timingConfirmed5m"),"trigger5m":ev.get("trigger5m"),
            "last15mClose":float(c[-1][4]) if c else None}

# V3.6 release validation trigger: no runtime behavior change.

# Validation trigger only; no runtime behavior change.

# Redeploy trigger only; no runtime behavior change.
