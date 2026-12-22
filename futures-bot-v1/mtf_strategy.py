"""BTCUSDC V4: independent long/short scalp channels on closed 15m/5m candles."""
import time

STRATEGY_VERSION = "BTCUSDC_SCALP_V4_3_SHORT_TERM_TREND_PRIORITY_DUAL_SIDE_15M_5M_1M_AUX_TP_PCT_FLOOR"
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


def _price_location(c1h,c15,price):
    """Recent 24h range position; advisory context only."""
    if len(c1h)>=24: sample=c1h[-24:]; timeframe="1h"
    elif len(c15)>=96: sample=c15[-96:]; timeframe="15m"
    else: return {"available":False,"zone":"UNKNOWN","reason":"区间样本不足"}
    high=max(float(x[2]) for x in sample); low=min(float(x[3]) for x in sample); width=high-low
    if width<=0: return {"available":False,"zone":"UNKNOWN","reason":"区间宽度无效"}
    pct=max(0.0,min(100.0,(float(price)-low)/width*100.0))
    zone="LOW" if pct<=30 else "HIGH" if pct>=70 else "MID"
    return {"available":True,"timeframe":timeframe,"lookbackBars":len(sample),
        "rangeHigh":high,"rangeLow":low,"positionPct":round(pct,2),"zone":zone,
        "label":{"LOW":"近期区间低位","MID":"近期区间中部","HIGH":"近期区间高位"}[zone]}


def _micro_timing_1m(c1m,side):
    """1m is advisory only; absent/opposing 1m data never gates an entry."""
    if c1m is None or len(c1m)<20:
        return {"available":False,"direction":"UNKNOWN","aligned":None,"label":"1分钟辅助数据不足，不影响候选信号"}
    values=_series(c1m); ema9=_ema(values,9); ema20=_ema(values,20)
    if ema9 is None or ema20 is None:
        return {"available":False,"direction":"UNKNOWN","aligned":None,"label":"1分钟均线数据不足，不影响候选信号"}
    row=c1m[-1]; op=float(row[1]); close=float(row[4]); prev=float(c1m[-2][4])
    prior_hi=max(float(x[2]) for x in c1m[-6:-1]); prior_lo=min(float(x[3]) for x in c1m[-6:-1])
    if close>ema9 and close>=prev:
        direction="BUY"; trigger="1M_MICRO_BREAKOUT" if close>prior_hi and close>op else "1M_EMA9_RECLAIM"
    elif close<ema9 and close<=prev:
        direction="SELL"; trigger="1M_MICRO_BREAKDOWN" if close<prior_lo and close<op else "1M_EMA9_REJECTION"
    else: direction="NEUTRAL"; trigger="1M_WAIT"
    aligned=(direction==side)
    label=("1分钟辅助同向："+trigger if aligned else
           "1分钟方向中性（仅参考，不拦截）" if direction=="NEUTRAL" else
           "1分钟暂未同向（仅参考，不拦截）")
    return {"available":True,"direction":direction,"aligned":aligned,"trigger":trigger,
        "close":close,"ema9":ema9,"ema20":ema20,"candleOpenAt":int(row[0]),"label":label}


def _side_evaluation(side, trend4h, bias1h, c1h, c15, c5, c1m, price,
                     e50_4h, e200_4h, ema20_1h, ema50_1h, location):
    """Evaluate BUY/SELL independently; higher timeframes provide context, not countertrend vetoes."""
    v15=_series(c15); e9=_ema(v15,9); e20=_ema(v15,20); atr15=_atr(c15)
    op,hi,lo,close,prev=map(float,(c15[-1][1],c15[-1][2],c15[-1][3],c15[-1][4],c15[-2][4]))
    prior_hi=max(float(r[2]) for r in c15[-6:-1]); prior_lo=min(float(r[3]) for r in c15[-6:-1])
    if side=="BUY":
        sweep=lo<prior_lo and close>prior_lo and close>op and close>=prev
        reclaim=bool(atr15 and e9 is not None and e20 is not None and
            lo<=max(e9,e20)+0.30*atr15 and hi>=min(e9,e20)-0.30*atr15 and
            close>e9 and close>op and close>=prev)
        continuation=bool(e20 is not None and close>e20 and close>op and close>=prev)
        breakout=close>prior_hi and close>op
        sweep_name="15M_SWEEP_RECLAIM_REVERSAL"
        reversal_name="15M_EMA_RECLAIM_REVERSAL"
        pull_name="15M_EMA_PULLBACK_RECLAIM"
        trend_name="15M_TREND_CONTINUATION"
        break_name="15M_STRUCTURE_BREAKOUT"
    else:
        sweep=hi>prior_hi and close<prior_hi and close<op and close<=prev
        reclaim=bool(atr15 and e9 is not None and e20 is not None and
            hi>=min(e9,e20)-0.30*atr15 and lo<=max(e9,e20)+0.30*atr15 and
            close<e9 and close<op and close<=prev)
        continuation=bool(e20 is not None and close<e20 and close<op and close<=prev)
        breakout=close<prior_lo and close<op
        sweep_name="15M_SWEEP_REJECTION_REVERSAL"
        reversal_name="15M_EMA_REJECTION_REVERSAL"
        pull_name="15M_EMA_PULLBACK_REJECT"
        trend_name="15M_TREND_CONTINUATION"
        break_name="15M_STRUCTURE_BREAKDOWN"

    e9_5=e20_5=atr5=None
    five_minute_pullback=False
    if c5 is None:
        confirm5=True; strong5=False; trigger5="5M_CONFIRMATION_NOT_CONFIGURED"
        local_alignment=bool(e9 is not None and e20 is not None and
            ((e9>=e20 and close>e20) if side=="BUY" else (e9<=e20 and close<e20)))
    else:
        v5=_series(c5); e9_5=_ema(v5,9); e20_5=_ema(v5,20); atr5=_atr(c5)
        op5=float(c5[-1][1]); close5=float(c5[-1][4]); prev5=float(c5[-2][4])
        prior5_hi=max(float(r[2]) for r in c5[-6:-1]); prior5_lo=min(float(r[3]) for r in c5[-6:-1])
        if side=="BUY":
            confirm5=bool(e9_5 is not None and close5>e9_5 and close5>=prev5)
            strong5=bool(confirm5 and close5>op5 and close5>prior5_hi)
            trigger5="5M_MICRO_BREAKOUT" if strong5 else ("5M_EMA9_SOFT_CONFIRM" if confirm5 else "5M_WAIT_BUY_CONFIRM")
            touched=bool(atr5 and e9_5 is not None and e20_5 is not None and min(float(x[3]) for x in c5[-3:])<=max(e9_5,e20_5)+0.20*atr5)
            five_minute_pullback=bool(touched and confirm5 and close5>op5)
            local_alignment=bool(e9 is not None and e20 is not None and e9>=e20 and close>e20)
        else:
            confirm5=bool(e9_5 is not None and close5<e9_5 and close5<=prev5)
            strong5=bool(confirm5 and close5<op5 and close5<prior5_lo)
            trigger5="5M_MICRO_BREAKDOWN" if strong5 else ("5M_EMA9_SOFT_CONFIRM" if confirm5 else "5M_WAIT_SELL_CONFIRM")
            touched=bool(atr5 and e9_5 is not None and e20_5 is not None and max(float(x[2]) for x in c5[-3:])>=min(e9_5,e20_5)-0.20*atr5)
            five_minute_pullback=bool(touched and confirm5 and close5<op5)
            local_alignment=bool(e9 is not None and e20 is not None and e9<=e20 and close<e20)

    side_bias="BULLISH" if side=="BUY" else "BEARISH"
    opposite_bias="BEARISH" if side=="BUY" else "BULLISH"
    opposite_side="SELL" if side=="BUY" else "BUY"
    aligned_votes=int(trend4h==side)+int(bias1h==side_bias)
    opposing_votes=int(trend4h==opposite_side)+int(bias1h==opposite_bias)

    # Short-term execution trend takes priority when BOTH closed 15m structure
    # and closed 5m confirmation agree. 4h/1h remain background context and
    # cannot veto a confirmed scalp-direction change.
    local_trend=("BUY" if side=="BUY" and local_alignment and confirm5 else
                 "SELL" if side=="SELL" and local_alignment and confirm5 else None)
    higher_trend=(trend4h if trend4h in ("BUY","SELL") else
                  "BUY" if bias1h=="BULLISH" else
                  "SELL" if bias1h=="BEARISH" else None)
    dominant_trend=local_trend or higher_trend
    countertrend=dominant_trend is not None and side!=dominant_trend
    context_aligned=not countertrend and (aligned_votes>0 or local_alignment)
    channels={"趋势延续":"未触发","顺势回踩":"未触发","逆势反转":"未触发",
              "短线突破":"未触发","5分钟回踩":"未触发"}
    channel=None; setup15=None

    if countertrend:
        # Countertrend requires a 15m liquidity sweep and a strong 5m micro-structure break.
        if sweep and strong5:
            channel="COUNTERTREND_REVERSAL"; setup15=sweep_name
            channels["逆势反转"]="通过："+sweep_name+" + "+trigger5+"（逆势强确认）"
        else:
            channels["逆势反转"]="逆主趋势：等待15分钟扫流动性反转 + 5分钟强确认"
    else:
        # Keep multiple trend-aligned entry paths to improve opportunity frequency.
        if breakout and strong5:
            channel="SHORT_TERM_BREAKOUT"; setup15=break_name
            channels["短线突破"]="通过："+break_name+" + "+trigger5
        elif sweep and confirm5:
            channel="TREND_PULLBACK"; setup15=sweep_name
            channels["顺势回踩"]="通过："+sweep_name+" + "+trigger5
        elif five_minute_pullback and local_alignment:
            channel="FIVE_MINUTE_PULLBACK"
            setup15="5M_EMA_PULLBACK_RECLAIM" if side=="BUY" else "5M_EMA_PULLBACK_REJECT"
            channels["5分钟回踩"]="通过："+setup15+" + "+trigger5
        elif reclaim and confirm5:
            channel="TREND_PULLBACK"; setup15=pull_name
            channels["顺势回踩"]="通过："+pull_name+" + "+trigger5
        elif continuation and confirm5 and context_aligned:
            channel="TREND_CONTINUATION"; setup15=trend_name
            channels["趋势延续"]="通过："+trend_name+" + "+trigger5

    if not continuation or not context_aligned:
        channels["趋势延续"]=("当前方向逆主趋势，普通趋势通道不触发" if countertrend
            else "等待15分钟方向延续形态及趋势/局部背景支持")
    if countertrend or not (reclaim or sweep):
        channels["顺势回踩"]=("当前方向逆主趋势，不按普通顺势回踩开仓" if countertrend
            else "等待15分钟同向EMA回踩/收复或拒绝")
    if not countertrend:
        channels["逆势反转"]="当前方向顺主趋势，逆势通道不作为常规入场"
    elif not (sweep and strong5):
        channels["逆势反转"]="等待15分钟扫流动性反转 + 5分钟强确认"
    if countertrend or not breakout:
        channels["短线突破"]=("当前方向逆主趋势，普通突破不触发" if countertrend
            else "等待15分钟收盘突破前5根结构并获5分钟确认")
    if countertrend or not five_minute_pullback or not local_alignment:
        channels["5分钟回踩"]=("当前方向逆主趋势，不按普通5分钟回踩开仓" if countertrend
            else "等待5分钟触及EMA后收复/拒绝，且15分钟局部方向一致")

    target=_structural_target_1h(c1h,side,price,TP_STRUCTURE_LOOKBACK_1H)
    zone=location.get("zone","UNKNOWN"); favorable=(zone=="LOW" if side=="BUY" else zone=="HIGH")
    micro=_micro_timing_1m(c1m,side)
    location_score=65 if favorable else 50 if zone=="MID" else 35 if zone in ("HIGH","LOW") else 45
    if micro.get("aligned") is True: location_score+=8
    elif micro.get("aligned") is False: location_score-=4
    if aligned_votes: location_score+=min(8,aligned_votes*4)
    elif opposing_votes: location_score-=min(6,opposing_votes*3)
    location_score=max(0,min(100,location_score))
    names={"TREND_CONTINUATION":"趋势延续","TREND_PULLBACK":"顺势回踩",
           "COUNTERTREND_REVERSAL":"逆势短线反转","SHORT_TERM_BREAKOUT":"短线结构突破",
           "FIVE_MINUTE_PULLBACK":"5分钟回踩"}
    candidate=None
    if channel:
        stamp=int(c15[-1][0]); timing=int(c5[-1][0]) if c5 is not None else None
        location_view={**location,"favorableForSide":bool(favorable),"qualityScore":location_score}
        candidate={"symbol":"BTCUSDC","side":side,"price":price,"tp":target,"targetStructure":target,
            "candle_close":stamp,"timing_candle_open":timing,"entry_type":"NEW",
            "entryChannel":channel,"entry_channel":channel,"setup":names[channel],
            "dominantTrend":dominant_trend,"isCountertrend":bool(countertrend),
            "setup15":setup15,"trigger5":trigger5,"priceLocation":location_view,
            "microTiming1m":micro,"entryQualityScore":location_score,
            "setup_id":f"{STRATEGY_VERSION}-{side}-{channel}-{stamp}-{timing or 0}",
            "strategy_version":STRATEGY_VERSION,
            "snapshot":{"ema50_4h":e50_4h,"ema200_4h":e200_4h,"trend4h":trend4h,
                "ema20_1h":ema20_1h,"ema50_1h":ema50_1h,"bias1h":bias1h,
                "ema9_15m":e9,"ema20_15m":e20,"ema9_5m":e9_5,"ema20_5m":e20_5,
                "entryPath":channel,"entryChannel":channel,"entryTrigger15m":True,
                "entryTiming5m":c5 is not None,"priceLocation":location_view,
                "microTiming1m":micro,"entryQualityScore":location_score,
                "tpMode":"1H_STRUCTURE_OR_0_7PCT_NET_NOTIONAL_FLOOR","exitMode":"TP_ONLY_NO_SL"}}
    trend_label="偏多" if trend4h=="BUY" else ("偏空" if trend4h=="SELL" else "不明确")
    hour_label={"BULLISH":"偏多","BEARISH":"偏空"}.get(bias1h,"中性")
    dominant_label={"BUY":"偏多","SELL":"偏空"}.get(dominant_trend,"未形成明确主方向")
    checks={"4小时趋势背景":"仅作背景参考；当前"+trend_label,
        "1小时趋势背景":"仅在4小时方向不明确时作为趋势备选；当前"+hour_label,
        "短线趋势优先级":("15分钟结构+5分钟确认形成短线主方向"+dominant_label+"；本方向逆势，只允许15分钟扫流动性反转+5分钟强确认"
            if countertrend else "主方向"+dominant_label+"；本方向顺势/当前无明确主方向，可按对应形态判断"),
        "价格位置":"当前"+location.get("label","区间位置不可用")+"；"+("对本方向有利" if favorable else "仅作参考，不作为硬性过滤"),
        "15分钟入场形态":"通过："+str(setup15) if setup15 else "未满足：等待15分钟反转、回踩、延续或局部突破",
        "5分钟辅助确认":"通过："+trigger5 if confirm5 else "未满足："+trigger5,
        "1分钟辅助定位":micro.get("label","不可用，不影响候选"),
        "开仓条件":"通过："+names[channel] if channel else "未满足：当前方向缺少15分钟形态+5分钟确认",
        "1小时结构止盈":"成交后优先使用结构位："+str(target) if target is not None else
            "无有效结构位；成交后按0.7%名义价值净利润底线兜底"}
    reason="候选通过："+names[channel] if candidate else "等待"+("做多" if side=="BUY" else "做空")+"形态；短线方向以15分钟结构+5分钟确认为主，4小时/1小时仅作背景；逆势仅允许15分钟扫流动性反转+5分钟强确认"
    return {"status":"SIGNAL" if candidate else "WAIT","side":side,"reason":reason,
        "dominantTrend":dominant_trend,"isCountertrend":bool(countertrend),
        "checks":checks,"channels":channels,"signal":candidate,"entryChannel":channel,
        "setup15":setup15,"trigger5":trigger5,"priceLocation":{**location,"favorableForSide":bool(favorable),"qualityScore":location_score},
        "microTiming1m":micro,"entryQualityScore":location_score,
        "trendPullback15m":bool((reclaim or sweep) and not countertrend),
        "trendPullbackConfirmed5m":bool((reclaim or sweep) and confirm5 and not countertrend),
        "reversalSide":side if channel=="COUNTERTREND_REVERSAL" else None,
        "reversalConfirmed5m":bool(channel=="COUNTERTREND_REVERSAL" and confirm5),
        "structureTargetPrice":target,
        "indicators":{"ema50_4h":e50_4h,"ema200_4h":e200_4h,"ema20_1h":ema20_1h,
            "ema50_1h":ema50_1h,"ema9_15m":e9,"ema20_15m":e20,
            "ema9_5m":e9_5,"ema20_5m":e20_5}}


def _evaluate(c4h,c1h,c15,c5=None,c1m=None):
    counts={"4h":len(c4h),"1h":len(c1h),"15m":len(c15)}
    mins={"15m":25}
    if c5 is not None: counts["5m"]=len(c5); mins["5m"]=26
    missing=[f"{k}数据不足（{counts[k]}/{mins[k]}根K线）" for k in mins if counts[k]<mins[k]]
    if missing:
        checks={"4小时主趋势":"仅作背景；数据不足时不阻止扫描",
            "1小时趋势背景":"仅作结构参考；数据不足时不阻止扫描",
            "15分钟入场形态":"数据不足",
            **({"5分钟辅助确认":"数据不足：至少需要26根已收盘5分钟K线"} if c5 is not None and len(c5)<26 else {}),
            "1小时结构止盈":"不作开仓硬门槛；无结构位时成交后按0.7%名义价值净利润底线计算"}
        side_diags={s:{"status":"WAIT","side":s,"reason":"；".join(missing),"checks":dict(checks),"channels":{},"signal":None}
                    for s in ("BUY","SELL")}
        return {"checks":checks,"side":None,"setup":None,"setup15":None,"signal":None,"signals":[],
            "sideDiagnostics":side_diags,"signalSides":[],"data_error":"；".join(missing),
            "target":None,"trend4h":None,"bias1h":"UNKNOWN"}
    price=float(c15[-1][4]); trend,e50,e200=_trend_direction(c4h)
    c1=_series(c1h); e20_1=_ema(c1,20); e50_1=_ema(c1,50); close1=float(c1h[-1][4]) if c1h else None
    if e20_1 is None or e50_1 is None: bias1="UNKNOWN"
    elif close1>e20_1 and e20_1>=e50_1: bias1="BULLISH"
    elif close1<e20_1 and e20_1<=e50_1: bias1="BEARISH"
    else: bias1="NEUTRAL"
    location=_price_location(c1h,c15,price)
    dominant_trend=(trend if trend in ("BUY","SELL") else
                    "BUY" if bias1=="BULLISH" else
                    "SELL" if bias1=="BEARISH" else None)
    dominant_label={"BUY":"偏多","SELL":"偏空"}.get(dominant_trend,"未形成明确主方向")
    side_diags={}; candidates=[]
    for side in ("BUY","SELL"):
        item=_side_evaluation(side,trend,bias1,c1h,c15,c5,c1m,price,e50,e200,e20_1,e50_1,location)
        side_diags[side]=item
        if item.get("signal"): candidates.append(item["signal"])
    first=candidates[0] if candidates else None
    checks={"4小时主趋势":"方向优先级最高；"+("偏多" if trend=="BUY" else "偏空" if trend=="SELL" else "方向不明确"),
        "1小时趋势背景":"仅在4小时方向不明确时作为趋势备选；"+("偏多" if bias1=="BULLISH" else "偏空" if bias1=="BEARISH" else "中性/数据不足"),
        "趋势方向约束":"主方向"+dominant_label+"；逆势只允许15分钟扫流动性反转+5分钟强确认，普通逆势突破/回踩不触发",
        "价格位置":location.get("label","区间位置不可用"),
        "15分钟入场形态":"多空至少一侧出现有效形态" if candidates else "多空均等待15分钟入场形态",
        "5分钟辅助确认":"通过：至少一侧5分钟确认有效" if candidates else "等待对应方向5分钟确认",
        "开仓条件":"通过：多空独立通道形成候选" if candidates else "等待多空各自独立入场条件",
        "1小时结构止盈":"止盈不参与开仓方向判定；成交后优先结构位，无结构位使用净利润底线"}
    return {"checks":checks,"side":first.get("side") if first else None,
        "setup":first.get("setup") if first else None,"setup15":first.get("setup15") if first else None,
        "signal":first,"signals":candidates,"signalSides":[x["side"] for x in candidates],
        "sideDiagnostics":side_diags,"target":first.get("targetStructure") if first else None,
        "structureTargetPrice":first.get("targetStructure") if first else None,
        "trend4h":trend,"bias1h":bias1,
        "dominantTrend":dominant_trend,
        "ema50_4h":e50,"ema200_4h":e200,
        "ema20_1h":e20_1,"ema50_1h":e50_1,
        "ema9_15m":side_diags["BUY"]["indicators"]["ema9_15m"],
        "ema20_15m":side_diags["BUY"]["indicators"]["ema20_15m"],
        "ema9_5m":side_diags["BUY"]["indicators"]["ema9_5m"],
        "ema20_5m":side_diags["BUY"]["indicators"]["ema20_5m"],
        "last15mClose":price,"timingConfirmed5m":bool(candidates),
        "trigger5m":first.get("trigger5") if first else None,
        "trendPullback15m":any(x.get("trendPullback15m") for x in side_diags.values()),
        "trendPullbackConfirmed5m":any(x.get("trendPullbackConfirmed5m") for x in side_diags.values()),
        "reversalSide":next((x["side"] for x in side_diags.values() if x.get("reversalSide")),None),
        "reversalConfirmed5m":any(x.get("reversalConfirmed5m") for x in side_diags.values()),
        "priceLocation":location,
        "microTiming1m":{"BUY":side_diags["BUY"]["microTiming1m"],"SELL":side_diags["SELL"]["microTiming1m"]},
        "dataQuality":{"4h":"READY" if trend is not None else "CONTEXT_UNAVAILABLE",
            "1h":"READY" if bias1!="UNKNOWN" else "CONTEXT_UNAVAILABLE",
            "15m":"READY","5m":"READY" if c5 is not None else "NOT_CONFIGURED",
            "1m":"READY" if c1m is not None and len(c1m)>=20 else "OPTIONAL_UNAVAILABLE"},
        "requiredKlines":mins,"optionalKlines":{"4h":205,"1h":55,"1m":20}}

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

def signals(c4h,c1h,c15,c5=None,now_ms=None,c1m=None):
    """Return 0-2 new-entry candidates from independent BUY and SELL evaluations."""
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    source=(c4h,c1h,c15) if c5 is None else (c4h,c1h,c15,c5)
    rows=[_closed_klines(x,now_ms)[0] for x in source]
    one_minute=_closed_klines(c1m,now_ms)[0] if c1m is not None else None
    return list(_evaluate(*rows,c1m=one_minute).get("signals") or [])


def signal(c4h,c1h,c15,c5=None,now_ms=None,c1m=None):
    """Backward-compatible helper returning the first candidate."""
    found=signals(c4h,c1h,c15,c5,now_ms,c1m)
    return found[0] if found else None


def diagnose(c4h,c1h,c15,c5=None,now_ms=None,c1m=None):
    now_ms=int(time.time()*1000) if now_ms is None else int(now_ms)
    source=(c4h,c1h,c15) if c5 is None else (c4h,c1h,c15,c5)
    raw=[list(x or []) for x in source]
    filtered=[_closed_klines(x,now_ms) for x in raw]
    a,b,c=[x[0] for x in filtered[:3]]; d=filtered[3][0] if c5 is not None else None
    one_minute_pair=_closed_klines(c1m,now_ms) if c1m is not None else (None,0)
    one_minute=one_minute_pair[0]
    ev=_evaluate(a,b,c,d,one_minute)
    counts={"4h":len(a),"1h":len(b),"15m":len(c)}
    closes={"4h":int(a[-1][6]) if a else None,"1h":int(b[-1][6]) if b else None,"15m":int(c[-1][6]) if c else None}
    forming={"4h":filtered[0][1],"1h":filtered[1][1],"15m":filtered[2][1]}
    if d is not None:
        counts["5m"]=len(d);closes["5m"]=int(d[-1][6]) if d else None;forming["5m"]=filtered[3][1]
    if c1m is not None:
        counts["1m"]=len(one_minute);closes["1m"]=int(one_minute[-1][6]) if one_minute else None;forming["1m"]=one_minute_pair[1]
    ages={k:max(0,round((now_ms-v)/1000,1)) if v is not None else None for k,v in closes.items()}
    found=ev.get("signals") or []; sides=ev.get("sideDiagnostics") or {}
    reason=("多空独立扫描完成："+", ".join(x["side"]+" "+str(x.get("entryChannel")) for x in found)
        if found else "；".join(sides.get(x,{}).get("reason","等待") for x in ("BUY","SELL")))
    return {"status":"SIGNAL" if found else "WAIT","strategyVersion":STRATEGY_VERSION,
        "reason":reason,"checks":ev.get("checks") or {},"signal":ev.get("signal"),
        "signals":found,"signalSides":[x["side"] for x in found],"sideDiagnostics":sides,
        "klineCount":counts,"formingKlinesExcluded":forming,"candleCloseAt":closes,
        "candleAgeSeconds":ages,
        "requiredKlines":ev.get("requiredKlines") or {},
        "optionalKlines":ev.get("optionalKlines") or {},
        "dataQuality":ev.get("dataQuality") or {},
        "dataError":ev.get("data_error"),"side":ev.get("side"),"trend4h":ev.get("trend4h"),
        "bias1h":ev.get("bias1h"),"dominantTrend":ev.get("dominantTrend"),
        "countertrendSides":[k for k,v in sides.items() if v.get("isCountertrend")],
        "setup":ev.get("setup"),"setup15":ev.get("setup15"),
        "targetPrice":ev.get("target"),"structureTargetPrice":ev.get("structureTargetPrice"),
        "estimatedTakeProfitPrice":None,"estimatedTakeProfitNetUSDC":None,
        "estimatedTakeProfitStatus":"等待按真实成交均价、数量及交易所精度估算",
        "entryModel":"V4_2_TREND_PRIORITY_DUAL_SIDE_15M_5M_WITH_1M_AUXILIARY",
        "priceLocation":ev.get("priceLocation"),"microTiming1m":ev.get("microTiming1m"),
        "bollingerModel":"NOT_USED_FOR_DIRECTION","exitMode":"TP_ONLY_NO_SL",
        "ema50_4h":ev.get("ema50_4h"),"ema200_4h":ev.get("ema200_4h"),
        "ema20_1h":ev.get("ema20_1h"),"ema50_1h":ev.get("ema50_1h"),
        "ema9_15m":ev.get("ema9_15m"),"ema20_15m":ev.get("ema20_15m"),
        "ema9_5m":ev.get("ema9_5m"),"ema20_5m":ev.get("ema20_5m"),
        "timingConfirmed5m":ev.get("timingConfirmed5m"),"trigger5m":ev.get("trigger5m"),
        "trendPullback15m":ev.get("trendPullback15m"),
        "trendPullbackConfirmed5m":ev.get("trendPullbackConfirmed5m"),
        "reversalSide":ev.get("reversalSide"),"reversalConfirmed5m":ev.get("reversalConfirmed5m"),
        "last15mClose":ev.get("last15mClose")}

# V4 dual-side release validation trigger: no runtime behavior change.

# Validation trigger only; no runtime behavior change.

# Redeploy trigger only; no runtime behavior change.
