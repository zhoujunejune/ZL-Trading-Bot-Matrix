import unittest
from unittest.mock import patch
import mtf_strategy
from mtf_strategy import (_closed_klines,_structural_target_1h,execution_levels,signals,diagnose,STRATEGY_VERSION,add_signal_diagnose)
from live_engine import STRATEGY_VERSION as LIVE_ENGINE_STRATEGY_VERSION

def candle(ts,o,h,l,c,d): return [ts,str(o),str(h),str(l),str(c),"100",ts+d-1]
def flat(n,d,p=100): return [candle(i*d,p,p+5,p-5,p,d) for i in range(n)]
def scenario(side,kind="sweep"):
    c4=flat(230,14400000);c1=flat(100,3600000);c15=flat(100,900000);c5=flat(40,300000)
    if side=="BUY":
        c15[-1]=candle(99*900000,100,108 if kind=="breakout" else 103,99 if kind=="breakout" else 89,106 if kind=="breakout" else 101,900000)
        c5[-1]=candle(39*300000,100,108 if kind=="breakout" else 107,99,107 if kind=="breakout" else 106,300000)
        if kind=="wait5": c5[-1]=candle(39*300000,101,102,98,99,300000)
    else:
        if kind=="breakout":
            c15[-1]=candle(99*900000,100,104,90,94,900000)
            c5[-1]=candle(39*300000,100,101,93,94,300000)
        else:
            c15[-1]=candle(99*900000,100,111,97,99,900000)
            c5[-1]=candle(39*300000,100,101,93,94,300000)
    return c4,c1,c15,c5

class DualSideScalpV4_2Tests(unittest.TestCase):
    def test_strategy_version_matches_live_engine(self):
        self.assertEqual(STRATEGY_VERSION,"BTCUSDC_SCALP_V4_3_SHORT_TERM_TREND_PRIORITY_DUAL_SIDE_15M_5M_1M_AUX_TP_PCT_FLOOR")
        self.assertEqual(LIVE_ENGINE_STRATEGY_VERSION,STRATEGY_VERSION)
    def test_closed_candles_and_insufficient_data(self):
        row=candle(61000,100,103,99,102,60000);d=diagnose([row],[row],[row],now_ms=60000)
        self.assertEqual(d["klineCount"],{"4h":0,"1h":0,"15m":0})
        self.assertEqual(d["formingKlinesExcluded"],{"4h":1,"1h":1,"15m":1})
        self.assertEqual(_closed_klines([[0,"100","101","99","100","1"]],10**12),([],1))
        self.assertFalse(signals([],[],[]))
    def test_flat_market_has_both_direction_diagnostics_and_no_candidate(self):
        a,b,_,_=scenario("BUY");d=diagnose(a,b,flat(100,900000),flat(40,300000),now_ms=10**12)
        self.assertEqual(d["status"],"WAIT");self.assertEqual(set(d["sideDiagnostics"]),{"BUY","SELL"})
        self.assertEqual(d["signalSides"],[])
    def test_bearish_4h_does_not_block_long_reversal(self):
        a,b,x,y=scenario("BUY")
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["sideDiagnostics"]["BUY"]["entryChannel"],"TREND_PULLBACK")
        self.assertEqual(r["signal"]["side"],"BUY")
    def test_bullish_4h_does_not_block_short_reversal(self):
        a,b,x,y=scenario("SELL")
        with patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",110.0,105.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["sideDiagnostics"]["SELL"]["entryChannel"],"TREND_PULLBACK")
        self.assertEqual(r["signal"]["side"],"SELL")
    def test_bearish_4h_does_not_block_confirmed_short_term_long_breakout(self):
        a,b,x,y=scenario("BUY","breakout")
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["sideDiagnostics"]["BUY"]["status"],"SIGNAL")
        self.assertEqual(r["sideDiagnostics"]["BUY"]["dominantTrend"],"BUY")
        self.assertEqual(r["sideDiagnostics"]["BUY"]["entryChannel"],"SHORT_TERM_BREAKOUT")

    def test_bullish_4h_does_not_block_confirmed_short_term_short_breakout(self):
        a,b,x,y=scenario("SELL","breakout")
        with patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",110.0,105.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["sideDiagnostics"]["SELL"]["status"],"SIGNAL")
        self.assertEqual(r["sideDiagnostics"]["SELL"]["dominantTrend"],"SELL")
        self.assertEqual(r["sideDiagnostics"]["SELL"]["entryChannel"],"SHORT_TERM_BREAKOUT")

    def test_4h_primary_trend_takes_priority_over_conflicting_1h_context(self):
        a,b,x,y=scenario("BUY","breakout")
        b=[candle(i*3600000,120-i*.2,121-i*.2,119-i*.2,120-i*.2,3600000) for i in range(100)]
        with patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",105.0,100.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["dominantTrend"],"BUY")
        self.assertEqual(r["sideDiagnostics"]["BUY"]["status"],"SIGNAL")
        self.assertEqual(r["sideDiagnostics"]["SELL"]["status"],"WAIT")

    def test_confirmed_short_term_long_can_override_bearish_4h(self):
        a,b,x,y=scenario("BUY")
        y[-1]=candle(39*300000,100,107,99,101,300000)
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["sideDiagnostics"]["BUY"]["status"],"SIGNAL")
        self.assertEqual(r["sideDiagnostics"]["BUY"]["dominantTrend"],"BUY")

    def test_short_term_breakout_requires_15m_structure_and_5m_micro_break(self):
        a,b,x,y=scenario("BUY","breakout")
        with patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",105.0,100.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["sideDiagnostics"]["BUY"]["entryChannel"],"SHORT_TERM_BREAKOUT")
        self.assertEqual(r["signal"]["trigger5"],"5M_MICRO_BREAKOUT")
    def test_reversal_waits_for_5m_soft_confirmation(self):
        a,b,x,y=scenario("BUY","wait5")
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["sideDiagnostics"]["BUY"]["status"],"WAIT")
    def test_signals_and_diagnostics_evaluate_sides_independently(self):
        a,b,x,y=scenario("BUY")
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)):
            found=signals(a,b,x,y,now_ms=10**12);d=diagnose(a,b,x,y,now_ms=10**12)
        self.assertEqual([x["side"] for x in found],["BUY"])
        self.assertEqual(d["signalSides"],["BUY"]);self.assertEqual(set(d["sideDiagnostics"]),{"BUY","SELL"})
    def test_1h_bias_is_context_not_hard_veto(self):
        a,b,x,y=scenario("BUY")
        b=[candle(i*3600000,120-i*.2,121-i*.2,119-i*.2,120-i*.2,3600000) for i in range(100)]
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["sideDiagnostics"]["BUY"]["status"],"SIGNAL")
    def test_structural_target_and_execution_helper_unchanged(self):
        vals=[(108,92),(106,93),(104,95),(110,94),(105,90),(102,96),(107,97),(104,98)]
        rows=[candle(i*3600000,100,h,l,100,3600000) for i,(h,l) in enumerate(vals)]
        self.assertEqual(_structural_target_1h(rows,"BUY",100,8),110)
        self.assertEqual(_structural_target_1h(rows,"SELL",100,8),90)
        self.assertAlmostEqual(execution_levels("BUY",48000,49000)["stop"],47600)
    def test_1h_becomes_primary_when_4h_direction_is_unclear(self):
        a,b,x,y=scenario("SELL","breakout")
        b=[candle(i*3600000,120-i*.2,121-i*.2,119-i*.2,120-i*.2,3600000) for i in range(100)]
        with patch.object(mtf_strategy,"_trend_direction",return_value=(None,None,None)):
            r=mtf_strategy._evaluate(a,b,x,y)
        self.assertEqual(r["dominantTrend"],"SELL")
        self.assertEqual(r["sideDiagnostics"]["SELL"]["status"],"SIGNAL")
        self.assertEqual(r["sideDiagnostics"]["BUY"]["status"],"WAIT")

    def test_higher_timeframe_shortage_is_context_only(self):
        _,_,c15,c5=scenario("BUY")
        with patch.object(mtf_strategy,"_trend_direction",return_value=(None,None,None)):
            result=mtf_strategy._evaluate([],[],c15,c5)
        self.assertEqual(result["sideDiagnostics"]["BUY"]["status"],"SIGNAL")
        self.assertEqual(result["dataQuality"]["4h"],"CONTEXT_UNAVAILABLE")
        self.assertEqual(result["dataQuality"]["1h"],"CONTEXT_UNAVAILABLE")

    def test_1m_is_auxiliary_and_does_not_gate_countertrend_signal(self):
        c4,c1,c15,c5=scenario("BUY"); c1m=flat(40,60000)
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)):
            result=mtf_strategy._evaluate(c4,c1,c15,c5,c1m)
        buy=result["sideDiagnostics"]["BUY"]
        self.assertEqual(buy["status"],"SIGNAL")
        self.assertTrue(buy["microTiming1m"]["available"])
        self.assertTrue(buy["priceLocation"]["available"])
        self.assertIn("entryQualityScore",buy["signal"])

    def test_missing_1m_does_not_block_signal(self):
        c4,c1,c15,c5=scenario("BUY")
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)):
            result=mtf_strategy._evaluate(c4,c1,c15,c5,None)
        self.assertEqual(result["sideDiagnostics"]["BUY"]["status"],"SIGNAL")
        self.assertFalse(result["sideDiagnostics"]["BUY"]["microTiming1m"]["available"])

    def test_range_location_identifies_low_mid_high(self):
        c1=flat(24,3600000)
        for i,row in enumerate(c1):
            row[2]=str(110+i*0.1); row[3]=str(90+i*0.1)
        self.assertEqual(mtf_strategy._price_location(c1,[],90)["zone"],"LOW")
        self.assertEqual(mtf_strategy._price_location(c1,[],120)["zone"],"HIGH")
        self.assertEqual(mtf_strategy._price_location(c1,[],101)["zone"],"MID")

    def test_five_minute_pullback_is_a_fifth_independent_channel(self):
        c15=flat(100,900000); c5=flat(40,300000)
        c15[-2]=candle(98*900000,100,106,99,102,900000)
        c15[-1]=candle(99*900000,104,108,103,106,900000)
        c5[-1]=candle(39*300000,100,103,99,102,300000)
        with patch.object(mtf_strategy,"_ema",side_effect=[105.0,103.0,101.0,100.0]), \
             patch.object(mtf_strategy,"_atr",side_effect=[10.0,10.0]):
            result=mtf_strategy._side_evaluation("BUY",None,"NEUTRAL",flat(40,3600000),
                c15,c5,None,106.0,None,None,None,None,
                {"available":False,"zone":"UNKNOWN","label":"不可用"})
        self.assertEqual(result["entryChannel"],"FIVE_MINUTE_PULLBACK")
        self.assertEqual(result["setup15"],"5M_EMA_PULLBACK_RECLAIM")

    def test_add_signal_path_is_unchanged_and_separate(self):
        x=flat(40,900000);y=flat(40,300000)
        x[-1]=candle(39*900000,99,102,98,101,900000);y[-1]=candle(39*300000,99,102,98,101,300000)
        with patch.object(mtf_strategy,"_ema",side_effect=[100.0,100.0,100.0]),patch.object(mtf_strategy,"_atr",side_effect=[10.0,10.0]):
            r=add_signal_diagnose(x,y,"BUY",now_ms=10**12)
        self.assertEqual(r["status"],"SIGNAL");self.assertEqual(r["signal"]["entry_type"],"ADD")
    def test_add_signal_requires_both_closed_timeframes(self):
        r=add_signal_diagnose(flat(40,900000),flat(10,300000),"BUY",now_ms=10**12)
        self.assertEqual(r["status"],"WAIT");self.assertIsNone(r["signal"])
