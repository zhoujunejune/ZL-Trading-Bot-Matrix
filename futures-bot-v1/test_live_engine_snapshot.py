import unittest
from unittest.mock import patch
import live_engine


class LiveEngineSnapshotTests(unittest.TestCase):
    def test_add_entry_monitor_explains_distance_and_signal_independently(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:BOTH"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"BOTH",
            "entry":90000.0,"qty":0.01,
            "entry_orders":[{"price":90000.0,"qty":0.01}]
        }
        state["add_entry_eligibility"]["BTCUSDC:BOTH"]={
            "entryCount":2,"side":"BUY","triggerPrice":82799.0,
            "referencePrice":90000.0,"distanceUSDC":7201.0,
            "requiredDistanceUSDC":7200.0,"distancePct":8.001,"requiredDistancePct":8.0,
            "ruleVersion":live_engine.ADD_ENTRY_RULE_VERSION,"triggeredAt":100
        }
        state["last_scan"]={"status":"WAIT","side":"BUY","lastPrice":84000.0,
                            "updatedAt":int(__import__("time").time())}
        monitor=live_engine.add_entry_monitor_snapshot(state,{})
        long=monitor["LONG"]
        short=monitor["SHORT"]
        self.assertEqual(long["entryCount"],1)
        self.assertTrue(long["thresholdTriggered"])
        self.assertFalse(long["signalMatched"])
        self.assertEqual(long["status"],"WAIT_SIGNAL")
        self.assertEqual(long["requiredDistanceUSDC"],7200.0)
        self.assertEqual(short["status"],"NO_POSITION")

    def test_add_entry_monitor_requires_strictly_latched_distance_and_current_signal(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:BOTH"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"BOTH",
            "entry":90000.0,"qty":0.01,
            "entry_orders":[{"price":90000.0,"qty":0.01}]
        }
        state["last_scan"]={"status":"SIGNAL","side":"BUY","lastPrice":84000.0,
                            "updatedAt":int(__import__("time").time())}
        monitor=live_engine.add_entry_monitor_snapshot(state,{})
        self.assertEqual(monitor["LONG"]["status"],"WAIT_DISTANCE")
        self.assertFalse(monitor["LONG"]["canAdd"])

    def test_add_entry_margin_schedule_is_based_on_first_entry_not_current_setting(self):
        self.assertEqual(live_engine.entry_margin_for_count(5.0,0),5.0)
        self.assertEqual(live_engine.entry_margin_for_count(5.0,1),5.5)
        self.assertEqual(live_engine.entry_margin_for_count(5.0,2),6.0)
        self.assertEqual(live_engine.entry_margin_for_count(10.0,1),11.0)
        self.assertEqual(live_engine.entry_margin_for_count(10.0,2),12.0)
        self.assertIsNone(live_engine.entry_margin_for_count(5.0,3))
        trade={"base_entry_margin_usdc":5.0,
               "entry_orders":[{"qty":0.01,"price":90000.0,"marginUSDC":5.0}]}
        self.assertEqual(live_engine.first_entry_margin_usdc(trade,30),5.0)
        self.assertEqual(live_engine.entry_margin_for_count(
            live_engine.first_entry_margin_usdc(trade,30),1),5.5)

    def test_legacy_first_entry_margin_is_migrated_from_confirmed_fill(self):
        trade={"entry":90000.0,"qty":0.001,
               "entry_orders":[{"qty":0.001,"price":90000.0}]}
        self.assertAlmostEqual(live_engine.first_entry_margin_usdc(trade,30),3.0)

    def test_add_entry_monitor_exposes_independent_direction_margin_bases(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
            "entry":90000.0,"qty":0.01,"base_entry_margin_usdc":5.0,
            "entry_orders":[{"price":90000.0,"qty":0.01,"marginUSDC":5.0}]
        }
        state["live_positions"]["BTCUSDC:SHORT"]={
            "symbol":"BTCUSDC","side":"SELL","positionSide":"SHORT",
            "entry":90000.0,"qty":0.01,"base_entry_margin_usdc":8.0,
            "entry_orders":[{"price":90000.0,"qty":0.01,"marginUSDC":8.0}]
        }
        monitor=live_engine.add_entry_monitor_snapshot(state,{},configured_margin_usdc=20.0,leverage=30)
        self.assertEqual(monitor["LONG"]["firstEntryMarginUSDC"],5.0)
        self.assertEqual(monitor["LONG"]["nextEntryMarginUSDC"],5.5)
        self.assertEqual(monitor["LONG"]["thirdEntryMarginUSDC"],6.0)
        self.assertEqual(monitor["SHORT"]["firstEntryMarginUSDC"],8.0)
        self.assertEqual(monitor["SHORT"]["nextEntryMarginUSDC"],8.8)
        self.assertEqual(monitor["SHORT"]["thirdEntryMarginUSDC"],9.6)

    def test_live_snapshot_exposes_saved_per_entry_margin(self):
        state=live_engine.blank()
        with (
            patch.object(live_engine,"load",return_value=state),
            patch.object(live_engine.live_control,"read",return_value={"enabled":False,"revision":1}),
            patch.object(live_engine,"read_control",return_value={"leverage":30}),
            patch.object(live_engine.live_settings,"read",return_value={"margin_usdc":5.0}),
            patch("wallet_view.public_wallet",return_value={"status":"ok","assets":{}}),
        ):
            result=live_engine.snapshot(
                {"running":True,"error":None,"wallet":None,"preflight":{}},
                {}
            )
        self.assertEqual(result["liveSizing"],{"margin_usdc":5.0})
        self.assertEqual(result["leverageConfigured"],30)
        self.assertEqual(result["exitMode"],"TP_ONLY_NO_SL")


if __name__=="__main__":
    unittest.main()


class AddEntryMonitorSnapshotTests(unittest.TestCase):
    def test_add_entry_distance_thresholds_are_8_and_10_percent_and_strict(self):
        self.assertEqual(live_engine.add_entry_distance_requirement(1,90000.0),(8.0,7200.0))
        self.assertEqual(live_engine.add_entry_distance_requirement(2,87000.0),(10.0,8700.0))

        first_trade={
            "entry":90000.0,
            "entry_orders":[{"price":90000.0,"qty":0.01}]
        }
        self.assertIsNone(live_engine.add_entry_trigger(first_trade,"BUY",82800.0))
        first_add=live_engine.add_entry_trigger(first_trade,"BUY",82799.0)
        self.assertEqual(first_add["requiredDistancePct"],8.0)
        self.assertEqual(first_add["requiredDistanceUSDC"],7200.0)

        second_trade={
            "entry":87000.0,
            "entry_orders":[
                {"price":90000.0,"qty":0.01},
                {"price":84000.0,"qty":0.01}
            ]
        }
        self.assertIsNone(live_engine.add_entry_trigger(second_trade,"BUY",78300.0))
        second_add=live_engine.add_entry_trigger(second_trade,"BUY",78299.0)
        self.assertEqual(second_add["requiredDistancePct"],10.0)
        self.assertEqual(second_add["requiredDistanceUSDC"],8700.0)

    def test_second_add_shows_distance_and_waiting_signal(self):
        import time
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
            "entry":90000.0,"qty":0.01,
            "entry_orders":[{"price":90000.0,"qty":0.01}]
        }
        state["last_scan"]={"status":"WAIT","updatedAt":int(time.time()),"lastPrice":84000.0}
        result=live_engine.add_entry_monitor_snapshot(state,{})
        long=result["LONG"]
        self.assertEqual(long["entryCount"],1)
        self.assertEqual(long["requiredDistanceUSDC"],7200.0)
        self.assertAlmostEqual(long["currentAdverseDistanceUSDC"],6000.0)
        self.assertFalse(long["thresholdTriggered"])
        self.assertEqual(long["status"],"WAIT_DISTANCE")

    def test_latched_second_add_requires_same_direction_signal(self):
        import time
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
            "entry":90000.0,"qty":0.01,
            "entry_orders":[{"price":90000.0,"qty":0.01}]
        }
        state["add_entry_eligibility"]["BTCUSDC:LONG"]={
            "entryCount":2,"side":"BUY","triggerPrice":82799.0,
            "referencePrice":90000.0,"distanceUSDC":7201.0,
            "distancePct":8.001,"requiredDistancePct":8.0,
            "requiredDistanceUSDC":7200.0,"ruleVersion":live_engine.ADD_ENTRY_RULE_VERSION
        }
        state["last_scan"]={"status":"WAIT","updatedAt":int(time.time()),"lastPrice":83000.0}
        result=live_engine.add_entry_monitor_snapshot(state,{})
        self.assertTrue(result["LONG"]["thresholdTriggered"])
        self.assertFalse(result["LONG"]["signalMatched"])
        self.assertEqual(result["LONG"]["status"],"WAIT_SIGNAL")

    def test_opposite_direction_signal_does_not_mark_add_ready(self):
        import time
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
            "entry":90000.0,"qty":0.01,
            "entry_orders":[{"price":90000.0,"qty":0.01}]
        }
        state["add_entry_eligibility"]["BTCUSDC:LONG"]={
            "entryCount":2,"side":"BUY","triggerPrice":82799.0,
            "referencePrice":90000.0,"distanceUSDC":7201.0,
            "distancePct":8.001,"requiredDistancePct":8.0,
            "requiredDistanceUSDC":7200.0,"ruleVersion":live_engine.ADD_ENTRY_RULE_VERSION
        }
        state["last_scan"]={"status":"SIGNAL","side":"SELL","updatedAt":int(time.time()),"lastPrice":83000.0}
        result=live_engine.add_entry_monitor_snapshot(state,{})
        self.assertFalse(result["LONG"]["signalMatched"])
        self.assertEqual(result["LONG"]["status"],"WAIT_SIGNAL")


if __name__=="__main__":
    unittest.main()
