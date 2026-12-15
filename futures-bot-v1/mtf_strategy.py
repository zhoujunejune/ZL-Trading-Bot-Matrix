"""BTCUSDC swing model: 4h trend, 1h pullback, 15m setup, 5m timing confirmation."""
import time

STRATEGY_VERSION = "BTCUSDC_SWING_V3_4H_TREND_1H_PULLBACK_15M_SETUP_5M_TIMING_TP1H"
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
        counts["5m"]=len(c5)
        mins["5m"]=26
    missing=[f"{k}数据不足（{counts[k]}/{mins[k]}根K线）" for k in mins if counts[k]<mins[k]]
    if missing:
        checks={"4小时主趋势":f"数据不足：{counts['4h']}/{mins['4h']}根" if counts['4h']<mins['4h'] else "等待计算",
                "1小时回调":f"数据不足：{counts['1h']}/{mins['1h']}根" if counts['1h']<mins['1h'] else "等待计算",
                "15分钟入场确认":f"数据不足：{counts['15m']}/{mins['15m']}根" if counts['15m']<mins['15m'] else "等待计算",
                **({"5分钟时机确认":"数据不足：至少需要26根已收盘5分钟K线"} if c5 is not None and len(c5)<26 else {}),
                "1小时结构止盈":"等待有效K线数据"}
        return {"checks":checks,"side":None,"setup":None,"signal":None,"data_error":"；".join(missing),"target":None}
    price=float(c15[-1][4])
    trend,e50,e200=_trend_direction(c4h)
    c1=_series(c1h);e20=_ema(c1,20);e50_1=_ema(c1,50);atr=_atr(c1h)
    op,hi,lo,cl=map(float,(c1h[-1][1],c1h[-1][2],c1h[-1][3],c1h[-1][4]))
    pull=False;setup=None
    # A pullback may occur in any of the latest four CLOSED 1h candles.
    # The latest 1h close must still be back on the 4h trend side of EMA20;
    # the 15m confirmation remains the actual entry trigger.
    recent=c1h[-RECENT_PULLBACK_LOOKBACK_1H:]
    if trend and atr and e20 is not None and e50_1 is not None and len(recent)==RECENT_PULLBACK_LOOKBACK_1H:
        if trend=="BUY":
            touched=any(float(r[3])<=e20+PULLBACK_TOUCH_ATR*atr and
                        float(r[3])>=e50_1-0.50*atr for r in recent)
            pull=touched and cl>e20
            setup="1H_RECENT_TREND_PULLBACK_RECLAIM" if pull else None
        else:
            touched=any(float(r[2])>=e20-PULLBACK_TOUCH_ATR*atr and
                        float(r[2])<=e50_1+0.50*atr for r in recent)
            pull=touched and cl<e20
            setup="1H_RECENT_TREND_PULLBACK_REJECT" if pull else None
    c15c=_series(c15);e9=_ema(c15c,9);e20_15=_ema(c15c,20)
    op15=float(c15[-1][1]);cl15=float(c15[-1][4]);prev15=float(c15[-2][4])
    confirm=bool(trend and e9 is not None and e20_15 is not None and
        ((trend=="BUY" and cl15>e9>e20_15 and cl15>=prev15 and cl15>op15) or
         (trend=="SELL" and cl15<e9<e20_15 and cl15<=prev15 and cl15<op15)))
    # 5m is an execution-timing layer, not an independent direction generator.
    e9_5=e20_5=None
    confirm5=True if c5 is None else False
    if c5 is not None and len(c5)>=26:
        c5c=_series(c5);e9_5=_ema(c5c,9);e20_5=_ema(c5c,20)
        op5=float(c5[-1][1]);cl5=float(c5[-1][4]);prev5=float(c5[-2][4])
        confirm5=bool(trend and e9_5 is not None and e20_5 is not None and
            ((trend=="BUY" and cl5>e9_5>e20_5 and cl5>=prev5 and cl5>op5) or
             (trend=="SELL" and cl5<e9_5<e20_5 and cl5<=prev5 and cl5<op5)))
    # Use the same confirmed 12-candle swing reference that the live TP engine uses.
    # Fees/slippage and the 1 USDC net floor are applied once by live_engine with
    # the projected exchange quantity, then recalculated after the actual fill.
    structure=_structural_target_1h(c1h,trend,price,TP_STRUCTURE_LOOKBACK_1H) if trend else None
    target=structure
    target_ok=target is not None and ((trend=="BUY" and target>price) or (trend=="SELL" and target<price))
    checks={"4小时主趋势":"通过：4小时EMA50/EMA200及斜率确认"+("做多" if trend=="BUY" else "做空") if trend else "未满足：4小时主趋势不明确",
            "1小时回调":"通过："+str(setup) if pull else "未满足：最近4根已收盘1小时K线内出现EMA20/EMA50回调触及，且最新1小时收盘恢复趋势方向",
            "15分钟入场确认":"通过：15分钟收盘方向与EMA9/EMA20确认" if confirm else "未满足：等待15分钟收盘方向与EMA9/EMA20确认",
            **({"5分钟时机确认":"通过：5分钟收盘方向与EMA9/EMA20同向确认" if confirm5 else "未满足：等待5分钟收盘方向与EMA9/EMA20同向确认"} if c5 is not None else {}),
            "1小时结构止盈":"通过：最近12根已收盘1小时K线结构目标有效" if target_ok else "未满足：最近12根1小时K线结构目标无效或不在盈利方向"}
    candidate=None
    if trend and pull and confirm and confirm5 and target_ok:
        stamp=int(c15[-1][0])
        candidate={"symbol":"BTCUSDC","side":trend,"price":price,"tp":target,"targetStructure":structure,
                   "candle_close":stamp,"timing_candle_open":int(c5[-1][0]) if c5 is not None else None,
                   "setup":setup,"setup_id":f"{STRATEGY_VERSION}-{trend}-{stamp}",
                   "strategy_version":STRATEGY_VERSION,
                   "snapshot":{"ema50_4h":e50,"ema200_4h":e200,"trend4h":trend,
                    "ema20_1h":e20,"ema50_1h":e50_1,"setup1h":setup,"ema9_15m":e9,
                    "ema20_15m":e20_15,"ema9_5m":e9_5,"ema20_5m":e20_5,
                    "entryTrigger15m":True,"entryTiming5m":c5 is not None,
                    "tpMode":"1H_TWELVE_CANDLE_STRUCTURE",
                    "exitMode":"TP_ONLY_NO_SL"}}
        checks["开仓条件"]="通过：4小时趋势、1小时回调、15分钟形态及5分钟时机确认全部通过" if c5 is not None else "通过：4小时趋势、1小时回调、15分钟确认全部通过"
    return {"checks":checks,"side":trend,"setup":setup,"signal":candidate,"target":target,
            "structureTargetPrice":structure,
            "ema50_4h":e50,"ema200_4h":e200,"ema20_1h":e20,"ema50_1h":e50_1,"ema9_15m":e9,"ema20_15m":e20_15,
            "ema9_5m":e9_5,"ema20_5m":e20_5,"timingConfirmed5m":confirm5}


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
            "entryModel":"4H_TREND_1H_PULLBACK_15M_SETUP_5M_TIMING" if c5 is not None else "4H_TREND_1H_PULLBACK_15M_CONFIRM",
            "bollingerModel":"NOT_USED_FOR_DIRECTION",
            "exitMode":"TP_ONLY_NO_SL","ema50_4h":ev.get("ema50_4h"),"ema200_4h":ev.get("ema200_4h"),
            "ema20_1h":ev.get("ema20_1h"),"ema50_1h":ev.get("ema50_1h"),
            "ema9_15m":ev.get("ema9_15m"),"ema20_15m":ev.get("ema20_15m"),
            "ema9_5m":ev.get("ema9_5m"),"ema20_5m":ev.get("ema20_5m"),
            "timingConfirmed5m":ev.get("timingConfirmed5m"),
            "last15mClose":float(c[-1][4]) if c else None}
