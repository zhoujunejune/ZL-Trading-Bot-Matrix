import unittest
from unittest.mock import patch
import mtf_strategy
from mtf_strategy import _closed_klines, _structural_target_1h, execution_levels, signal, signals, diagnose, STRATEGY_VERSION
from live_engine import STRATEGY_VERSION as LIVE_ENGINE_STRATEGY_VERSION


def candle(ts,o,h,l,c,d): return [ts,str(o),str(h),str(l),str(c),"100",ts+d-1]
def flat(n,d,p=90000): return [candle(i*d,p,p+5,p-5,p,d) for i in range(n)]


class SwingStrategyTests(unittest.TestCase):
    def test_strategy_version_matches_engine(self):
        self.assertEqual(STRATEGY_VERSION,"BTCUSDC_SWING_V1_4H_TREND_1H_PULLBACK_15M_CONFIRM_TP1H")
        self.assertEqual(LIVE_ENGINE_STRATEGY_VERSION,STRATEGY_VERSION)
    def test_forming_candles_excluded(self):
        row=candle(61000,100,103,99,102,60000)
        d=diagnose([row],[row],[row],now_ms=60000)
        self.assertEqual(d["klineCount"],{"4h":0,"1h":0,"15m":0})
        self.assertEqual(d["formingKlinesExcluded"],{"4h":1,"1h":1,"15m":1})
    def test_missing_close_timestamp_fails_closed(self):
        self.assertEqual(_closed_klines([[0,"100","101","99","100","1"]],10**12),([],1))
    def test_requires_three_timeframes(self): self.assertIsNone(signal([],[],[]))
    def test_flat_market_waits(self):
        rows4,rows1,rows15=flat(230,14400000),flat(100,3600000),flat(100,900000)
        self.assertEqual(diagnose(rows4,rows1,rows15,now_ms=10**12)["status"],"WAIT")
        self.assertFalse(signals(rows4,rows1,rows15,now_ms=10**12))
    def test_structural_target_uses_latest_five_hourly_candles(self):
        rows=[candle(i*3600000,100,h,l,100,3600000) for i,(h,l) in enumerate([(108,92),(107,93),(106,94),(105,95),(104,96),(103,97),(102,98),(101,99)])]
        self.assertEqual(_structural_target_1h(rows,"BUY",100),101)
        self.assertEqual(_structural_target_1h(rows,"SELL",100),99)
    def test_entry_gate_uses_twelve_candle_target_when_latest_five_have_no_target(self):
        rows4=flat(230,14400000,100)
        rows1=[candle(i*3600000,100,101,99,100,3600000) for i in range(100)]
        # Only the older seven candles in the 12-candle window contain a target above entry.
        for i in range(88,95):
            rows1[i]=candle(i*3600000,100,110,99,100,3600000)
        rows1[-1]=candle(99*3600000,100,101,99,101,3600000)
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
        self.assertTrue(result["checks"]["1小时结构止盈"].startswith("通过"))

    def test_stop_math_helper_unchanged(self):
        self.assertAlmostEqual(execution_levels("BUY",48000,49000)["stop"],47600)
        self.assertAlmostEqual(execution_levels("SELL",48000,47000)["stop"],48400)
    def test_diagnostics_report_new_periods(self):
        d=diagnose(flat(230,14400000),flat(100,3600000),flat(100,900000),now_ms=10**12)
        self.assertEqual(set(d["candleCloseAt"]),{"4h","1h","15m"})
        self.assertEqual(d["entryModel"],"4H_TREND_1H_PULLBACK_15M_CONFIRM")
        self.assertEqual(d["exitMode"],"TP_ONLY_NO_SL")
        self.assertEqual(set(d["checks"]),{"4小时主趋势","1小时回调","15分钟入场确认","1小时结构止盈"})
