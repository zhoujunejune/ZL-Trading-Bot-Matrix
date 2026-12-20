import unittest
from unittest.mock import patch
import mtf_strategy
from mtf_strategy import (_closed_klines, _structural_target_1h, execution_levels, signal, signals, diagnose, STRATEGY_VERSION, add_signal_diagnose)
from live_engine import STRATEGY_VERSION as LIVE_ENGINE_STRATEGY_VERSION


def candle(ts,o,h,l,c,d): return [ts,str(o),str(h),str(l),str(c),"100",ts+d-1]
def flat(n,d,p=90000): return [candle(i*d,p,p+5,p-5,p,d) for i in range(n)]


class SwingStrategyTests(unittest.TestCase):
    def test_strategy_version_matches_engine(self):
        self.assertEqual(STRATEGY_VERSION,"BTCUSDC_SWING_V3_6_TREND_PULLBACK_15M_5M_CONFIRM_TP_PCT_FLOOR")
        self.assertEqual(LIVE_ENGINE_STRATEGY_VERSION,STRATEGY_VERSION)
    def test_forming_candles_excluded(self):
        row=candle(61000,100,103,99,102,60000)
        d=diagnose([row],[row],[row],now_ms=60000)
        self.assertEqual(d["klineCount"],{"4h":0,"1h":0,"15m":0})
        self.assertEqual(d["formingKlinesExcluded"],{"4h":1,"1h":1,"15m":1})
        self.assertNotIn("1 USDC",d["checks"]["1小时结构止盈"])
    def test_missing_close_timestamp_fails_closed(self):
        self.assertEqual(_closed_klines([[0,"100","101","99","100","1"]],10**12),([],1))
    def test_requires_three_timeframes(self): self.assertIsNone(signal([],[],[]))
    def test_flat_market_waits(self):
        rows4,rows1,rows15=flat(230,14400000),flat(100,3600000),flat(100,900000)
        self.assertEqual(diagnose(rows4,rows1,rows15,now_ms=10**12)["status"],"WAIT")
        self.assertFalse(signals(rows4,rows1,rows15,now_ms=10**12))

    def test_15m_sweep_reclaim_plus_5m_breakout_creates_long_new_entry_when_4h_unclear(self):
        rows4=flat(230,14400000,100)
        rows1=flat(100,3600000,100)
        rows15=flat(100,900000,100)
        rows15[-1]=candle(99*900000,100,103,89,101,900000)
        rows5=flat(30,300000,100)
        rows5[-1]=candle(29*300000,100,107,99,106,300000)
        with patch.object(mtf_strategy,"_trend_direction",return_value=(None,100.0,100.0)):
            result=mtf_strategy._evaluate(rows4,rows1,rows15,rows5)
        self.assertIsNotNone(result["signal"])
        self.assertEqual(result["signal"]["side"],"BUY")
        self.assertEqual(result["signal"]["setup15"],"15M_SWEEP_RECLAIM_REVERSAL")
        self.assertEqual(result["signal"]["snapshot"]["entryPath"],"15M_SWEEP_REVERSAL")

    def test_15m_sweep_reversal_waits_without_5m_close_breakout(self):
        rows4=flat(230,14400000,100)
        rows1=flat(100,3600000,100)
        rows15=flat(100,900000,100)
        rows15[-1]=candle(99*900000,100,103,89,101,900000)
        rows5=flat(30,300000,100)
        with patch.object(mtf_strategy,"_trend_direction",return_value=(None,100.0,100.0)):
            result=mtf_strategy._evaluate(rows4,rows1,rows15,rows5)
        self.assertIsNone(result["signal"])
        self.assertFalse(result["reversalConfirmed5m"])

    def test_v36_trend_pullback_long_uses_light_five_minute_confirmation(self):
        rows4=flat(230,14400000,100)
        rows1=flat(100,3600000,100)
        rows15=flat(100,900000,100)
        rows15[-1]=candle(99*900000,99,102,100.5,101,900000)
        rows5=flat(30,300000,100)
        rows5[-1]=candle(29*300000,100,102,99,101,300000)
        # 1h EMA20/50, 15m EMA9/20, 5m EMA9/20
        with patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",105.0,100.0)), \
             patch.object(mtf_strategy,"_ema",side_effect=[100.0,95.0,98.0,100.0,100.0,100.0]), \
             patch.object(mtf_strategy,"_atr",return_value=10.0):
            result=mtf_strategy._evaluate(rows4,rows1,rows15,rows5)
        self.assertIsNotNone(result["signal"])
        self.assertEqual(result["signal"]["snapshot"]["entryPath"],"TREND_PULLBACK")
        self.assertEqual(result["signal"]["setup15"],"15M_TREND_PULLBACK_RECLAIM")
        self.assertEqual(result["signal"]["trigger5"],"5M_TREND_PULLBACK_SOFT_CONFIRM")

    def test_v36_trend_pullback_short_is_symmetric(self):
        rows4=flat(230,14400000,100)
        rows1=flat(100,3600000,100)
        rows15=flat(100,900000,100)
        rows15[-1]=candle(99*900000,101,100.5,98,99,900000)
        rows5=flat(30,300000,100)
        rows5[-1]=candle(29*300000,100,101,98,99,300000)
        with patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",95.0,100.0)), \
             patch.object(mtf_strategy,"_ema",side_effect=[100.0,105.0,102.0,100.0,100.0,100.0]), \
             patch.object(mtf_strategy,"_atr",return_value=10.0):
            result=mtf_strategy._evaluate(rows4,rows1,rows15,rows5)
        self.assertIsNotNone(result["signal"])
        self.assertEqual(result["signal"]["snapshot"]["entryPath"],"TREND_PULLBACK")
        self.assertEqual(result["signal"]["setup15"],"15M_TREND_PULLBACK_REJECT")

    def test_v36_pullback_waits_when_five_minute_confirmation_is_not_aligned(self):
        rows4=flat(230,14400000,100)
        rows1=flat(100,3600000,100)
        rows15=flat(100,900000,100)
        rows15[-1]=candle(99*900000,99,102,100.5,101,900000)
        rows5=flat(30,300000,100)
        rows5[-1]=candle(29*300000,102,103,99,99,300000)
        with patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",105.0,100.0)), \
             patch.object(mtf_strategy,"_ema",side_effect=[100.0,95.0,98.0,100.0,99.0,100.0]), \
             patch.object(mtf_strategy,"_atr",return_value=10.0):
            result=mtf_strategy._evaluate(rows4,rows1,rows15,rows5)
        self.assertIsNone(result["signal"])

    def test_structural_target_uses_confirmed_swing_high_and_low(self):
        values=[(108,92),(106,93),(104,95),(110,94),(105,90),(102,96),(107,97),(104,98)]
        rows=[candle(i*3600000,100,h,l,100,3600000) for i,(h,l) in enumerate(values)]
        self.assertEqual(_structural_target_1h(rows,"BUY",100,lookback=8),110)
        self.assertEqual(_structural_target_1h(rows,"SELL",100,lookback=8),90)

    def test_unconfirmed_edge_wick_is_not_a_structural_target(self):
        rows=[candle(i*3600000,100,101,99,100,3600000) for i in range(12)]
        rows[-1]=candle(11*3600000,100,120,99,100,3600000)
        self.assertIsNone(_structural_target_1h(rows,"BUY",100,lookback=12))
    def test_entry_gate_uses_twelve_candle_target_when_latest_five_have_no_target(self):
        rows4=flat(230,14400000,100)
        rows1=[candle(i*3600000,100,101,99,100,3600000) for i in range(100)]
        # A confirmed pivot high sits in the older part of the 12-candle window;
        # the latest five candles contain no valid swing high above entry.
        rows1[88]=candle(88*3600000,100,101,99,100,3600000)
        rows1[89]=candle(89*3600000,100,102,99,100,3600000)
        rows1[90]=candle(90*3600000,100,110,99,100,3600000)
        rows1[91]=candle(91*3600000,100,103,99,100,3600000)
        rows1[92]=candle(92*3600000,100,102,99,100,3600000)
        rows1[-1]=candle(99*3600000,100,102,99,101,3600000)
        rows15=flat(100,900000,100)
        rows15[-2]=candle(98*900000,100,102,99,101,900000)
        rows15[-1]=candle(99*900000,100,103,99,102,900000)
        with (
            patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",105.0,100.0)),
            patch.object(mtf_strategy,"_ema",side_effect=[100.0,95.0,101.0,100.0]),
            patch.object(mtf_strategy,"_atr",return_value=10.0),
        ):
            result=mtf_strategy._evaluate(rows4,rows1,rows15)
        self.assertIsNotNone(result["signal"])
        self.assertAlmostEqual(result["signal"]["targetStructure"],110.0)
        self.assertEqual(result["signal"]["targetStructure"],110.0)
        self.assertIn("结构位有效",result["checks"]["1小时结构止盈"])
        self.assertEqual(result["signal"]["snapshot"]["tpMode"],"1H_STRUCTURE_OR_0_7PCT_NET_NOTIONAL_FLOOR")
        self.assertNotIn("1 USDC",result["checks"]["1小时结构止盈"])

    def test_recent_hourly_pullback_can_confirm_on_later_closed_hour(self):
        rows4=flat(230,14400000,100)
        rows1=[candle(i*3600000,89,90,88,89,3600000) for i in range(100)]
        # A pullback touch occurred two closed candles ago; latest candle
        # has already resumed below EMA20 but did not itself touch the zone.
        rows1[-3]=candle(97*3600000,98,96,94,95,3600000)
        rows1[-2]=candle(98*3600000,95,96,93,94,3600000)
        rows1[-1]=candle(99*3600000,94,95,87,93,3600000)
        rows15=flat(100,900000,90)
        rows15[-2]=candle(98*900000,91,92,89,90,900000)
        rows15[-1]=candle(99*900000,90,91,88,89,900000)
        with (
            patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)),
            patch.object(mtf_strategy,"_ema",side_effect=[100.0,110.0,90.0,95.0]),
            patch.object(mtf_strategy,"_atr",return_value=10.0),
        ):
            result=mtf_strategy._evaluate(rows4,rows1,rows15)
        self.assertTrue(result["checks"]["1小时回调"].startswith("通过"))
        self.assertEqual(result["setup"],"1H_RECENT_TREND_PULLBACK_REJECT")
        self.assertIsNotNone(result["signal"])

    def test_recent_pullback_rejects_when_no_touch_in_window(self):
        rows4=flat(230,14400000,100)
        rows1=[candle(i*3600000,89,90,88,89,3600000) for i in range(100)]
        rows15=flat(100,900000,90)
        with (
            patch.object(mtf_strategy,"_trend_direction",return_value=("SELL",105.0,110.0)),
            patch.object(mtf_strategy,"_ema",side_effect=[100.0,110.0,90.0,95.0]),
            patch.object(mtf_strategy,"_atr",return_value=10.0),
        ):
            result=mtf_strategy._evaluate(rows4,rows1,rows15)
        self.assertFalse(result["checks"]["1小时回调"].startswith("通过"))

    def test_five_minute_timing_confirms_or_rejects_existing_15m_setup(self):
        rows4=flat(230,14400000,100)
        rows1=[candle(i*3600000,100,101,99,100,3600000) for i in range(100)]
        rows1[88]=candle(88*3600000,100,101,99,100,3600000)
        rows1[89]=candle(89*3600000,100,102,99,100,3600000)
        rows1[90]=candle(90*3600000,100,110,99,100,3600000)
        rows1[91]=candle(91*3600000,100,103,99,100,3600000)
        rows1[92]=candle(92*3600000,100,102,99,100,3600000)
        rows1[-1]=candle(99*3600000,100,102,99,101,3600000)
        rows15=flat(100,900000,100)
        rows15[-2]=candle(98*900000,100,102,99,101,900000)
        rows15[-1]=candle(99*900000,100,103,99,102,900000)
        rows5=flat(30,300000,100)
        rows5[-1]=candle(29*300000,101,103,100,102,300000)
        side_effect=[100.0,95.0,101.0,100.0,101.0,100.0]
        with (patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",105.0,100.0)),
              patch.object(mtf_strategy,"_ema",side_effect=side_effect),
              patch.object(mtf_strategy,"_atr",return_value=10.0)):
            accepted=mtf_strategy._evaluate(rows4,rows1,rows15,rows5)
        self.assertIsNotNone(accepted["signal"])
        self.assertTrue(accepted["checks"]["5分钟辅助确认"].startswith("通过"))
        rows5[-1]=candle(29*300000,102,103,99,100,300000)
        with (patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",105.0,100.0)),
              patch.object(mtf_strategy,"_ema",side_effect=side_effect),
              patch.object(mtf_strategy,"_atr",return_value=10.0)):
            rejected=mtf_strategy._evaluate(rows4,rows1,rows15,rows5)
        self.assertIsNotNone(rejected["signal"])
        self.assertTrue(rejected["checks"]["5分钟辅助确认"].startswith("通过"))

    def test_five_minute_diagnostics_fail_closed_when_data_is_missing(self):
        d=diagnose(flat(230,14400000),flat(100,3600000),flat(100,900000),[],now_ms=10**12)
        self.assertEqual(d["klineCount"]["5m"],0)
        self.assertIn("5分钟辅助确认",d["checks"])
        self.assertTrue(d["checks"]["5分钟辅助确认"].startswith("数据不足"))

    def test_stop_math_helper_unchanged(self):
        self.assertAlmostEqual(execution_levels("BUY",48000,49000)["stop"],47600)
        self.assertAlmostEqual(execution_levels("SELL",48000,47000)["stop"],48400)
    def test_diagnostics_report_new_periods(self):
        d=diagnose(flat(230,14400000),flat(100,3600000),flat(100,900000),now_ms=10**12)
        self.assertEqual(set(d["candleCloseAt"]),{"4h","1h","15m"})
        self.assertEqual(d["entryModel"],"V3_6_TREND_PLUS_EMA_PULLBACK_PLUS_15M_SWEEP_REVERSAL")
        self.assertEqual(d["exitMode"],"TP_ONLY_NO_SL")
        self.assertEqual(set(d["checks"]),{"4小时主趋势","1小时回调","1小时趋势背景","15分钟入场形态","1小时结构止盈"})
    def test_v31_allows_trend_continuation_without_a_fresh_hourly_pullback(self):
        rows4=flat(230,14400000,100)
        rows1=[candle(i*3600000,100,102,99,101,3600000) for i in range(100)]
        rows1[88]=candle(88*3600000,100,102,98,101,3600000)
        rows1[89]=candle(89*3600000,100,103,98,101,3600000)
        rows1[90]=candle(90*3600000,100,110,98,101,3600000)
        rows1[91]=candle(91*3600000,100,103,98,101,3600000)
        rows1[92]=candle(92*3600000,100,102,98,101,3600000)
        rows15=flat(100,900000,100)
        rows15[-2]=candle(98*900000,100,102,99,101,900000)
        rows15[-1]=candle(99*900000,100,104,100,103,900000)
        with (
            patch.object(mtf_strategy,"_trend_direction",return_value=("BUY",105.0,100.0)),
            patch.object(mtf_strategy,"_ema",side_effect=[90.0,85.0,101.0,100.0]),
            patch.object(mtf_strategy,"_atr",return_value=10.0),
        ):
            result=mtf_strategy._evaluate(rows4,rows1,rows15)
        self.assertFalse(result["checks"]["1小时回调"].startswith("通过"))
        self.assertTrue(result["checks"]["1小时趋势背景"].startswith("通过"))
        self.assertIsNotNone(result["signal"])
        self.assertEqual(result["setup"],"1H_TREND_CONTINUATION_CONTEXT")



class IndependentAddSignalTests(unittest.TestCase):
    def test_add_signal_is_independent_of_four_hour_and_one_hour_trend_gates(self):
        rows15=flat(40,900000,100)
        rows5=flat(40,300000,100)
        rows15[-1]=candle(39*900000,99,102,98,101,900000)
        rows5[-1]=candle(39*300000,99,102,98,101,300000)
        with patch.object(mtf_strategy,"_ema",side_effect=[100.0,100.0,100.0]), \
             patch.object(mtf_strategy,"_atr",side_effect=[10.0,10.0]):
            result=add_signal_diagnose(rows15,rows5,"BUY",now_ms=10**12)
        self.assertEqual(result["status"],"SIGNAL")
        self.assertEqual(result["signal"]["side"],"BUY")
        self.assertEqual(result["signal"]["entry_type"],"ADD")
        self.assertTrue(result["checks"]["15分钟补仓形态"].startswith("通过"))
        self.assertTrue(result["checks"]["5分钟补仓确认"].startswith("通过"))

    def test_short_add_signal_uses_independent_bearish_reversal(self):
        rows15=flat(40,900000,100)
        rows5=flat(40,300000,100)
        rows15[-1]=candle(39*900000,101,102,98,99,900000)
        rows5[-1]=candle(39*300000,101,102,98,99,300000)
        with patch.object(mtf_strategy,"_ema",side_effect=[100.0,100.0,100.0]), \
             patch.object(mtf_strategy,"_atr",side_effect=[10.0,10.0]):
            result=add_signal_diagnose(rows15,rows5,"SELL",now_ms=10**12)
        self.assertEqual(result["status"],"SIGNAL")
        self.assertEqual(result["signal"]["side"],"SELL")
        self.assertTrue(result["checks"]["15分钟补仓形态"].startswith("通过"))
        self.assertTrue(result["checks"]["5分钟补仓确认"].startswith("通过"))

    def test_add_signal_fails_closed_without_both_closed_timeframes(self):
        rows15=flat(40,900000,100)
        rows5=flat(10,300000,100)
        result=add_signal_diagnose(rows15,rows5,"BUY",now_ms=10**12)
        self.assertEqual(result["status"],"WAIT")
        self.assertIsNone(result["signal"])
        self.assertIn("5分钟补仓确认",result["checks"])

    def test_add_signal_v2_accepts_later_soft_five_minute_confirmation(self):
        rows15=flat(40,900000,100)
        rows5=flat(40,300000,100)
        rows15[-1]=candle(39*900000,99,102,98,101,900000)
        # A red 5m candle can still confirm if its close holds above the
        # previous close and EMA9; the old green-body requirement rejected it.
        rows5[-1]=candle(39*300000,102,103,100,101,300000)
        with patch.object(mtf_strategy,"_ema",side_effect=[100.0,100.0,100.0]), \
             patch.object(mtf_strategy,"_atr",side_effect=[10.0,10.0]):
            result=add_signal_diagnose(rows15,rows5,"BUY",now_ms=10**12)
        self.assertEqual(result["status"],"SIGNAL")
        self.assertEqual(result["signal"]["trigger5"],"5M_ADD_EMA9_SOFT_CONFIRM")
        self.assertGreater(result["signal"]["max_chase_distance_usdc"],0)
        self.assertEqual(result["handoffWindowMinutes"],16)

    def test_add_signal_v2_soft_confirmation_is_symmetric_for_short(self):
        rows15=flat(40,900000,100)
        rows5=flat(40,300000,100)
        rows15[-1]=candle(39*900000,101,102,98,99,900000)
        rows5[-1]=candle(39*300000,98,99,97,99,300000)
        with patch.object(mtf_strategy,"_ema",side_effect=[100.0,100.0,100.0]), \
             patch.object(mtf_strategy,"_atr",side_effect=[10.0,10.0]):
            result=add_signal_diagnose(rows15,rows5,"SELL",now_ms=10**12)
        self.assertEqual(result["status"],"SIGNAL")
        self.assertEqual(result["signal"]["trigger5"],"5M_ADD_EMA9_SOFT_CONFIRM")


# Validation trigger only.

# Post-deploy verification trigger only.
