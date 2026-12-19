"""Offline safety regression tests: no network access and no real orders."""
import pathlib
import tempfile
import unittest
from unittest.mock import patch,MagicMock

import live_control
import live_engine

class LiveSwitchTests(unittest.TestCase):
    def test_entry_only_mode_never_arms_daily_stop_loss_lock(self):
        self.assertFalse(live_engine.should_latch_daily_loss_lock(False,10))
        self.assertFalse(live_engine.should_latch_daily_loss_lock(True,10))
        self.assertFalse(live_engine.should_latch_daily_loss_lock(True,99))

    def setUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.path=pathlib.Path(self.dir.name)/"live-control.json"
        self.p=patch.object(live_control,"PATH",self.path)
        self.p.start()
    def tearDown(self):
        self.p.stop();self.dir.cleanup()
    def test_off_by_default_and_disarm_on_restart(self):
        self.assertFalse(live_control.read()["enabled"])
        live_control.save_enabled(True)
        self.assertTrue(live_control.read()["enabled"])
        live_control.disarm_at_startup()
        self.assertFalse(live_control.read()["enabled"])
    def test_corrupt_control_fails_closed(self):
        self.path.write_text("{broken")
        with self.assertRaises(Exception):live_control.read()
    def test_hedge_mode_uses_explicit_side(self):
        self.assertEqual(live_engine.position_side("BUY",True),"LONG")
        self.assertEqual(live_engine.position_side("SELL",True),"SHORT")
        self.assertEqual(live_engine.position_side("BUY",False),"BOTH")

    def test_halt_persists_reason_and_disarms_switch(self):
        state=live_engine.blank()
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_engine.live_control,"save_enabled") as disarm:
            live_engine.halt(state,"test reconciliation failure")
        self.assertTrue(state["halt"])
        self.assertEqual(state["halt_reason"],"test reconciliation failure")
        save.assert_called_once_with(state)
        disarm.assert_called_once_with(False)

class DynamicExecutionLevelTests(unittest.TestCase):
    def test_structural_stop_is_rebased_to_fill_and_risk_capped(self):
        levels=live_engine.dynamic_execution_levels("BUY",100.1,100.0,99.5,101.0,30,0.25)
        self.assertTrue(levels["valid"])
        self.assertAlmostEqual(levels["stop"],99.6)
        self.assertAlmostEqual(levels["riskDistance"],0.5)
        capped=live_engine.dynamic_execution_levels("BUY",100.0,100.0,98.0,103.0,30,0.25)
        self.assertTrue(capped["valid"])
        self.assertAlmostEqual(capped["riskDistance"],100.0*0.25/30)

    def test_short_structural_stop_is_above_entry(self):
        levels=live_engine.dynamic_execution_levels("SELL",100.0,100.0,100.5,99.0,30,0.25)
        self.assertTrue(levels["valid"])
        self.assertGreater(levels["stop"],100.0)
        self.assertLess(levels["tp"] if "tp" in levels else 99.0,100.0)

    def test_market_fill_crossing_old_target_rebases_target_instead_of_locking(self):
        long_levels=live_engine.dynamic_execution_levels("BUY",101.2,100.0,99.1666667,101.0,30,0.25)
        self.assertTrue(long_levels["valid"])
        self.assertAlmostEqual(long_levels["tp"],102.2,places=5)
        self.assertLess(long_levels["stop"],101.2)
        short_levels=live_engine.dynamic_execution_levels("SELL",98.8,100.0,100.8333333,99.0,30,0.25)
        self.assertTrue(short_levels["valid"])
        self.assertAlmostEqual(short_levels["tp"],97.8,places=5)
        self.assertGreater(short_levels["stop"],98.8)

    def test_fill_rebases_stop_to_25_percent_margin_loss_ceiling(self):
        levels=live_engine.dynamic_execution_levels("SELL",99.0,100.0,100.9,99.5,30,0.25)
        self.assertTrue(levels["valid"])
        self.assertLessEqual(levels["riskDistance"],99.0*0.25/30+1e-9)


class ManualExitReconciliationTests(unittest.TestCase):
    def test_manual_close_does_not_request_income_or_latch_a_stop_loss(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:BOTH"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"BOTH","entry":100.0,
            "qty":1.0,"at":1,"opened_at_ms":1000,"algo_ids":[],"exit_mode":"MANUAL"
        }
        class Fake:
            def positions(self): return []
            def algo_open(self,symbol): return []
            def call(self,method,path,params=None,signed=False):
                if path=="/fapi/v1/income":
                    raise AssertionError("manual exit mode must not require income accounting")
                return []
        with patch.object(live_engine,"persist",return_value=None):
            unknown=live_engine.reconcile(Fake(),state,False)
        self.assertEqual(unknown,[])
        self.assertNotIn("BTCUSDC:BOTH",state["live_positions"])
        self.assertFalse(state["halt"])
        self.assertEqual(state["history"][-1]["reason"],"MANUAL_EXIT")

class EntryOnlySizingTests(unittest.TestCase):
    def test_entry_quantity_uses_available_wallet_times_leverage_notional(self):
        market={"filters":[]}
        with patch.object(live_engine.bot,"quantity_for",return_value=0.012) as sizing:
            result=live_engine.entry_quantity(100.0,50000.0,market,30)
        self.assertEqual(result,0.012)
        args,kwargs=sizing.call_args
        self.assertEqual(args[0],100.0)
        self.assertEqual(args[1],50000.0)
        self.assertAlmostEqual(args[2],50000.0/30.0)
        self.assertEqual(kwargs["risk_fraction"],1.0)
        self.assertEqual(kwargs["margin_fraction"],1.0)
        self.assertEqual(kwargs["leverage"],30.0)


class LiveExecutionSafetyTests(unittest.TestCase):
    def test_unarmed_live_tick_scans_signals_but_never_submits_orders(self):
        state=live_engine.blank()
        api=MagicMock()
        api.info.return_value={"BTCUSDC":{"status":"TRADING","contractType":"PERPETUAL","marginAsset":"USDC"}}
        api.candles.return_value=[[0,1,1,1,100,1,0,0,0,0,0,0]]*100
        controls={"entry_enabled":True,"emergency_stop":False,
            "leverage":30,"risk_fraction":.25,"max_margin_fraction":1.0}
        with patch.object(live_engine,"read_control",return_value=controls), \
             patch.object(live_engine.live_control,"read",return_value={"enabled":False}), \
             patch.object(live_engine.bot,"KILL_FILE",new=MagicMock(exists=lambda:False)), \
             patch.object(live_engine,"user_strategy",return_value=None), \
             patch.object(live_engine,"strategy_diagnose",return_value={"note":"等待均线条件"}), \
             patch.object(live_engine,"persist",return_value=None):
            live_engine.tick(api,state,True)
        self.assertEqual(api.candles.call_count,4)
        self.assertEqual([call.args[1] for call in api.candles.call_args_list],["4h","1h","15m","5m"])
        self.assertEqual(state["last_scan"]["status"],"WAIT")
        self.assertIn("等待",state["last_scan"]["reason"])
        api.call.assert_not_called()
        api.positions.assert_called_once_with()
    def test_tp_only_entry_places_one_take_profit_and_never_a_stop(self):
        state=live_engine.blank()
        s={"symbol":"BTCUSDC","side":"BUY","price":100.0,
            "targetStructure":103.0,"tp":102.9,"candle_close":10,"strength":1}
        p={"symbol":"BTCUSDC","positionSide":"LONG","positionAmt":"1","entryPrice":"100"}
        class Fake:
            def __init__(self):self.orders=[];self.placed=False
            def positions(self):return [p] if self.placed else []
            def candles(self,symbol,interval,limit=100):
                return [[0,100,103,99,101,1,0,0,0,0,0,0] for _ in range(12)]
            def algo_open(self,symbol):return list(getattr(self,"algos",[]))
            def call(self,method,path,params=None,signed=False):
                if method=="POST" and path=="/fapi/v1/order":
                    self.placed=True;self.orders.append(("entry",params));return {"orderId":100,"status":"FILLED"}
                if method=="POST" and path=="/fapi/v1/algoOrder":
                    self.orders.append(("algo",params))
                    self.algos=[{"symbol":params["symbol"],"side":params["side"],
                        "positionSide":params["positionSide"],"orderType":params["type"],
                        "quantity":params["quantity"],"triggerPrice":params["triggerPrice"],
                        "algoId":501,"clientAlgoId":params["clientAlgoId"],"algoStatus":"NEW"}]
                    return {"algoId":501}
                return {}
        fake=Fake()
        with patch.object(live_engine,"persist",return_value=None), patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            live_engine.enter(fake,state,s,1.0,{"filters":[
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
            {"filterType":"PRICE_FILTER","tickSize":"0.1"}]},True,30)
        trade=state["live_positions"]["BTCUSDC:LONG"]
        self.assertIsNone(state["pending"])
        self.assertEqual(trade["exit_mode"],"TP_ONLY")
        self.assertIsNone(trade["stop"])
        self.assertGreater(trade["tp"],trade["entry"])
        self.assertEqual(trade["algo_ids"],[501])
        self.assertEqual([x[0] for x in fake.orders],["entry","algo"])
        tp=fake.orders[1][1]
        self.assertEqual(tp["type"],"TAKE_PROFIT_MARKET")
        self.assertEqual(tp["positionSide"],"LONG")
        self.assertEqual(float(tp["quantity"]),1.0)
        self.assertNotIn("closePosition",tp)
        self.assertNotIn("reduceOnly",tp)
        self.assertFalse(any("STOP" in str(x[1].get("type","")) for x in fake.orders if x[0]=="algo"))
    def test_reject_foreign_positions_before_market_order(self):
        state=live_engine.blank()
        s={"symbol":"BTCUSDC","side":"BUY","distance":1.5,"stop":98.5,"tp":102.0}
        class Fake:
            def positions(self):
                return [{"symbol":"ETHUSDT","positionSide":"SHORT",
                         "positionAmt":"-1"}]
            def call(self,method,path,params=None,signed=False):
                if path=="/fapi/v1/order":raise AssertionError("MUST NOT SUBMIT")
                return {}
        with self.assertRaises(RuntimeError):
            live_engine.enter(Fake(),state,s,1,{},True,10)
        self.assertIsNone(state["pending"])


class TakeProfitProfitFloorTests(unittest.TestCase):
    def setUp(self):
        self.info={"filters":[
            {"filterType":"PRICE_FILTER","tickSize":"0.1"},
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}

    def test_long_tp_meets_half_usdc_estimated_net_after_costs(self):
        target=live_engine.minimum_net_profit_target("BUY",50000.0,0.003,self.info,0.5)
        net=live_engine.estimate_tp_net_profit("BUY",50000.0,0.003,target,self.info)
        self.assertGreaterEqual(net,0.5)
        self.assertGreater(target,50000.0)

    def test_short_tp_meets_half_usdc_estimated_net_after_costs(self):
        target=live_engine.minimum_net_profit_target("SELL",50000.0,0.003,self.info,0.5)
        net=live_engine.estimate_tp_net_profit("SELL",50000.0,0.003,target,self.info)
        self.assertGreaterEqual(net,0.5)
        self.assertLess(target,50000.0)

    def test_minimum_profit_target_rounds_away_from_entry(self):
        long_target=live_engine.minimum_net_profit_target("BUY",50000.0,0.003,self.info,0.5)
        short_target=live_engine.minimum_net_profit_target("SELL",50000.0,0.003,self.info,0.5)
        tick=0.1
        self.assertAlmostEqual(long_target/tick,round(long_target/tick))
        self.assertAlmostEqual(short_target/tick,round(short_target/tick))
        self.assertGreaterEqual(live_engine.estimate_tp_net_profit("BUY",50000,0.003,long_target,self.info),0.5)
        self.assertGreaterEqual(live_engine.estimate_tp_net_profit("SELL",50000,0.003,short_target,self.info),0.5)


class HedgePositionSlotTests(unittest.TestCase):
    def test_long_and_short_have_independent_slots(self):
        self.assertEqual(live_engine.position_key("BTCUSDC","LONG"),"BTCUSDC:LONG")
        self.assertEqual(live_engine.position_key("BTCUSDC","SHORT"),"BTCUSDC:SHORT")
        self.assertNotEqual(live_engine.position_key("BTCUSDC","LONG"),
                            live_engine.position_key("BTCUSDC","SHORT"))

    def test_legacy_symbol_slot_migrates_without_losing_position(self):
        state={"halt":False,"pending":None,"live_positions":{
            "BTCUSDC":{"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100}
        },"last_signals":{},"last_scan":{},"history":[]}
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"state.json"
            p.write_text(__import__("json").dumps(state))
            with patch.object(live_engine,"STATE_FILE",p):
                loaded=live_engine.load()
        self.assertIn("BTCUSDC:LONG",loaded["live_positions"])
        self.assertEqual(loaded["live_positions"]["BTCUSDC:LONG"]["entry"],100)

    def test_one_way_mode_has_a_single_both_slot(self):
        self.assertEqual(live_engine.position_key("BTCUSDC",
                         live_engine.position_side("BUY",False)),"BTCUSDC:BOTH")


class DirectionalMultiPositionEntryTests(unittest.TestCase):
    def test_opposite_direction_can_open_while_one_side_is_owned_and_uses_cross_margin(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100.0,
            "qty":0.01,"exit_mode":"MANUAL","algo_ids":[]}
        existing={"symbol":"BTCUSDC","positionSide":"LONG","positionAmt":"0.01","entryPrice":"90000"}
        short={"symbol":"BTCUSDC","positionSide":"SHORT","positionAmt":"-0.01","entryPrice":"89900"}
        class Fake:
            def __init__(self):
                self.rows=[existing];self.margin_modes=[];self.order_params=None
            def positions(self):return list(self.rows)
            def info(self):return {"BTCUSDC":{"filters":[]}}
            def candles(self,symbol,interval,limit=100):
                return [[0,89900,90100,89500,89900,1,0,0,0,0,0,0] for _ in range(12)]
            def algo_open(self,symbol):return list(getattr(self,"algos",[]))
            def call(self,method,path,params=None,signed=False):
                if path=="/fapi/v1/marginType":
                    self.margin_modes.append(params["marginType"]);return {}
                if method=="POST" and path=="/fapi/v1/order":
                    self.order_params=params;self.rows.append(short);return {"status":"FILLED"}
                if method=="POST" and path=="/fapi/v1/algoOrder":
                    self.tp_params=params
                    self.algos=[{"symbol":params["symbol"],"side":params["side"],
                        "positionSide":params["positionSide"],"orderType":params["type"],
                        "quantity":params["quantity"],"triggerPrice":params["triggerPrice"],
                        "algoId":778,"clientAlgoId":params["clientAlgoId"],"algoStatus":"NEW"}]
                    return {"algoId":778}
                return {}
        api=Fake()
        with patch.object(live_engine,"persist",return_value=None), patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            entered=live_engine.enter(api,state,{"symbol":"BTCUSDC","side":"SELL","price":89900,"tp":89700,"targetStructure":89600},0.01,
                {"filters":[{"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
                            {"filterType":"PRICE_FILTER","tickSize":"0.1"}]},True,30)
        self.assertTrue(entered)
        self.assertIn("BTCUSDC:LONG",state["live_positions"])
        self.assertIn("BTCUSDC:SHORT",state["live_positions"])
        self.assertEqual(api.margin_modes,[])
        self.assertEqual(api.order_params["positionSide"],"SHORT")
        self.assertEqual(state["live_positions"]["BTCUSDC:SHORT"]["exit_mode"],"TP_ONLY")
        self.assertEqual(api.tp_params["type"],"TAKE_PROFIT_MARKET")
        self.assertEqual(api.tp_params["positionSide"],"SHORT")
        self.assertIn("quantity",api.tp_params)
        self.assertNotIn("closePosition",api.tp_params)

    def test_same_direction_second_entry_is_rejected(self):
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100.0}
        api=MagicMock()
        entered=live_engine.enter(api,state,{"symbol":"BTCUSDC","side":"BUY"},0.01,{},True,30)
        self.assertFalse(entered)
        api.call.assert_not_called()

if __name__=="__main__":unittest.main()


class DirectionalThreeEntryGateTests(unittest.TestCase):
    def test_long_second_entry_latches_after_strict_6_5_percent_cross_and_survives_retrace(self):
        trade={"side":"BUY","entry":100000.0,"qty":1.0,
               "entry_orders":[{"price":100000.0,"qty":1.0}]}
        state=live_engine.blank()
        self.assertFalse(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:LONG",trade,"BUY",93500.0))
        self.assertTrue(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:LONG",trade,"BUY",93499.99))
        activation=state["add_entry_eligibility"]["BTCUSDC:LONG"]
        self.assertTrue(live_engine.directional_add_eligibility(
            trade,"BUY",98000.0,activation)[0])
        self.assertFalse(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:LONG",trade,"BUY",98000.0))
        self.assertEqual(state["add_entry_eligibility"]["BTCUSDC:LONG"],activation)

    def test_short_second_entry_latches_after_strict_6_5_percent_cross_and_survives_retrace(self):
        trade={"side":"SELL","entry":100000.0,"qty":1.0,
               "entry_orders":[{"price":100000.0,"qty":1.0}]}
        state=live_engine.blank()
        self.assertFalse(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:SHORT",trade,"SELL",106500.0))
        self.assertTrue(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:SHORT",trade,"SELL",106500.01))
        activation=state["add_entry_eligibility"]["BTCUSDC:SHORT"]
        self.assertTrue(live_engine.directional_add_eligibility(
            trade,"SELL",102000.0,activation)[0])

    def test_third_entry_uses_exchange_weighted_average_and_strict_8_5_percent(self):
        trade={"side":"BUY","entry":90000.0,"qty":2.0,
               "entry_orders":[{"price":100000.0,"qty":1.0},{"price":80000.0,"qty":1.0}]}
        state=live_engine.blank()
        self.assertFalse(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:LONG",trade,"BUY",82350.0))
        self.assertTrue(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:LONG",trade,"BUY",82349.99))
        self.assertTrue(live_engine.directional_add_eligibility(
            trade,"BUY",89000.0,state["add_entry_eligibility"]["BTCUSDC:LONG"])[0])

    def test_third_short_entry_uses_exchange_weighted_average_and_strict_8_5_percent(self):
        trade={"side":"SELL","entry":90000.0,"qty":2.0,
               "entry_orders":[{"price":80000.0,"qty":1.0},{"price":100000.0,"qty":1.0}]}
        state=live_engine.blank()
        self.assertTrue(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:SHORT",trade,"SELL",97650.01))
        self.assertTrue(live_engine.directional_add_eligibility(
            trade,"SELL",91000.0,state["add_entry_eligibility"]["BTCUSDC:SHORT"])[0])

    def test_activation_is_directional_and_persistent_across_restart(self):
        long_trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100000.0,"qty":1.0,
                    "entry_orders":[{"price":100000.0,"qty":1.0}]}
        short_trade={"side":"SELL","entry":100000.0,"qty":1.0,
                     "entry_orders":[{"price":100000.0,"qty":1.0}]}
        state=live_engine.blank()
        state["live_positions"]["BTCUSDC:LONG"]=long_trade
        self.assertTrue(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:LONG",long_trade,"BUY",93499.0))
        self.assertFalse(live_engine.directional_add_eligibility(
            short_trade,"SELL",106001.0,None)[0])
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)/"state.json"
            with patch.object(live_engine,"STATE_FILE",path):
                live_engine.persist(state)
                restored=live_engine.load()
        activation=restored["add_entry_eligibility"]["BTCUSDC:LONG"]
        self.assertTrue(live_engine.directional_add_eligibility(
            long_trade,"BUY",99000.0,activation)[0])
        self.assertNotIn("BTCUSDC:SHORT",restored["add_entry_eligibility"])

    def test_activation_is_consumed_only_by_successful_add_and_next_level_rearms(self):
        trade={"side":"BUY","entry":100000.0,"qty":1.0,
               "entry_orders":[{"price":100000.0,"qty":1.0}]}
        state=live_engine.blank()
        live_engine.refresh_add_entry_eligibility(state,"BTCUSDC:LONG",trade,"BUY",93499.0)
        state["add_entry_eligibility"].pop("BTCUSDC:LONG")
        two_entry_trade={"side":"BUY","entry":97000.0,"qty":2.0,
            "entry_orders":[{"price":100000.0,"qty":1.0},{"price":94000.0,"qty":1.0}]}
        self.assertTrue(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:LONG",two_entry_trade,"BUY",88754.99))
        self.assertEqual(state["add_entry_eligibility"]["BTCUSDC:LONG"]["entryCount"],3)

    def test_legacy_add_eligibility_below_new_percentage_is_cleared(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100000.0,
               "qty":1.0,"entry_orders":[{"price":100000.0,"qty":1.0}]}
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)/"state.json"
            state=live_engine.blank()
            state["live_positions"]["BTCUSDC:LONG"]=trade
            state["add_entry_eligibility"]["BTCUSDC:LONG"]={
                "entryCount":2,"side":"BUY","referencePrice":100000.0,
                "distanceUSDC":6001.0,"requiredDistanceUSDC":6000.0,
                "triggerPrice":93999.0,"triggeredAt":1}
            path.write_text(__import__("json").dumps(state))
            with patch.object(live_engine,"STATE_FILE",path):
                restored=live_engine.load()
            self.assertNotIn("BTCUSDC:LONG",restored["add_entry_eligibility"])

    def test_legacy_add_eligibility_above_new_percentage_is_preserved_and_migrated(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":100000.0,
               "qty":1.0,"entry_orders":[{"price":100000.0,"qty":1.0}]}
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)/"state.json"
            state=live_engine.blank()
            state["live_positions"]["BTCUSDC:LONG"]=trade
            state["add_entry_eligibility"]["BTCUSDC:LONG"]={
                "entryCount":2,"side":"BUY","referencePrice":100000.0,
                "distanceUSDC":7000.0,"requiredDistanceUSDC":6000.0,
                "triggerPrice":93000.0,"triggeredAt":1}
            path.write_text(__import__("json").dumps(state))
            with patch.object(live_engine,"STATE_FILE",path):
                restored=live_engine.load()
            activation=restored["add_entry_eligibility"]["BTCUSDC:LONG"]
            self.assertEqual(activation["ruleVersion"],live_engine.ADD_ENTRY_RULE_VERSION)
            self.assertAlmostEqual(activation["requiredDistancePct"],6.5)
            self.assertAlmostEqual(activation["requiredDistanceUSDC"],6500.0)

    def test_three_entries_is_a_hard_directional_limit(self):
        trade={"side":"BUY","entry":90000.0,"qty":3.0,
               "entry_orders":[{"price":100000.0},{"price":90000.0},{"price":80000.0}]}
        state=live_engine.blank()
        self.assertFalse(live_engine.refresh_add_entry_eligibility(
            state,"BTCUSDC:LONG",trade,"BUY",1.0))
        allowed,reason,count=live_engine.directional_add_eligibility(trade,"BUY",1.0,None)
        self.assertFalse(allowed)
        self.assertEqual(count,3)
        self.assertIn("3笔",reason)


class TakeProfitReplacementTests(unittest.TestCase):
    class FakeAPI:
        def __init__(self,fail_new_once=False,post_errors=None):
            self.post_errors=list(post_errors or [])
            self.algos=[
                {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                 "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
                 "triggerPrice":"51000","algoId":500,"clientAlgoId":"ZLTP_old","algoStatus":"NEW"},
                {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                 "orderType":"STOP_MARKET","closePosition":True,
                 "triggerPrice":"45000","algoId":501,"clientAlgoId":"OWNER_MANUAL_SL","algoStatus":"NEW"}]
            self.next_id=502
            self.deleted=[]
            self.fail_new_once=fail_new_once
        def algo_open(self,symbol):
            return [dict(x) for x in self.algos if x.get("symbol")==symbol]
        def call(self,method,path,params=None,signed=False):
            if method=="DELETE" and path=="/fapi/v1/algoOrder":
                self.deleted.append(str(params["algoId"]))
                self.algos=[x for x in self.algos if str(x.get("algoId"))!=str(params["algoId"])]
                return {}
            if method=="POST" and path=="/fapi/v1/algoOrder":
                if self.post_errors:
                    raise RuntimeError(self.post_errors.pop(0))
                if self.fail_new_once:
                    self.fail_new_once=False
                    raise RuntimeError("HTTP 503 simulated new TP failure")
                row={"symbol":params["symbol"],"side":params["side"],
                     "positionSide":params["positionSide"],"orderType":params["type"],
                     "closePosition":params.get("closePosition",False),
                     "quantity":params.get("quantity"),
                     "triggerPrice":params["triggerPrice"],"algoId":self.next_id,
                     "clientAlgoId":params["clientAlgoId"],"algoStatus":"NEW"}
                self.next_id+=1
                self.algos.append(row)
                return {"algoId":row["algoId"]}
            raise AssertionError("Unexpected exchange request: "+method+" "+path)

    def test_refresh_replaces_only_owned_tp_and_preserves_manual_stop(self):
        api=self.FakeAPI()
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":50000.0,
               "qty":0.02,"tp":51000.0,"tp_algo_id":500,"algo_ids":[500],"exit_mode":"TP_ONLY"}
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            new_id=live_engine.refresh_tp_only(api,trade,info,True,52000.0)
        self.assertEqual(new_id,502)
        self.assertEqual(api.deleted,["500"])
        self.assertTrue(any(str(x["algoId"])=="501" and x["orderType"]=="STOP_MARKET" for x in api.algos))
        self.assertFalse(any(str(x["algoId"])=="500" for x in api.algos))
        self.assertEqual(trade["tp"],52000.0)

    def test_recovered_bot_tp_below_one_usdc_floor_is_replaced_and_verified(self):
        api=self.FakeAPI()
        api.algos[0]["triggerPrice"]="50010"
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":50000.0,
               "qty":0.02,"tp":50010.0,"tp_algo_id":500,"algo_ids":[500],"exit_mode":"TP_ONLY"}
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine.bot,"TAKER_FEE",0.0005), \
             patch.object(live_engine.bot,"PAPER_SLIPPAGE",0.0002), \
             patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            new_id=live_engine.install_tp_only(api,trade,info,True)
        self.assertEqual(new_id,502)
        self.assertEqual(api.deleted,["500"])
        new=next(x for x in api.algos if str(x["algoId"])==str(new_id))
        self.assertEqual(new["quantity"],"0.02")
        self.assertGreaterEqual(
            live_engine.estimate_tp_net_profit("BUY",50000.0,0.02,float(new["triggerPrice"]),info),
            live_engine.minimum_net_profit_floor_usdc(50000.0,0.02,info))
        self.assertTrue(any(str(x["algoId"])=="501" and x["orderType"]=="STOP_MARKET" for x in api.algos))

    def test_recovered_bot_tp_with_stale_quantity_is_replaced_to_cover_exchange_position(self):
        api=self.FakeAPI()
        api.algos[0]["closePosition"]=False
        api.algos[0]["quantity"]="0.01"
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":50000.0,
               "qty":0.02,"tp":51000.0,"tp_algo_id":500,"algo_ids":[500],"exit_mode":"TP_ONLY"}
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine.bot,"TAKER_FEE",0.0005), \
             patch.object(live_engine.bot,"PAPER_SLIPPAGE",0.0002), \
             patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            new_id=live_engine.install_tp_only(api,trade,info,True)
        self.assertEqual(new_id,502)
        self.assertEqual(api.deleted,["500"])
        new=next(x for x in api.algos if str(x["algoId"])==str(new_id))
        self.assertEqual(new["quantity"],"0.02")
        self.assertGreaterEqual(
            live_engine.estimate_tp_net_profit("BUY",50000.0,0.02,float(new["triggerPrice"]),info),
            live_engine.minimum_net_profit_floor_usdc(50000.0,0.02,info))
        self.assertTrue(any(str(x["algoId"])=="502" and x["orderType"]=="TAKE_PROFIT_MARKET" for x in api.algos))

    def test_failed_new_tp_keeps_previous_tp_and_stop_untouched(self):
        api=self.FakeAPI(fail_new_once=True)
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":50000.0,
               "qty":0.02,"tp":51000.0,"tp_algo_id":500,"algo_ids":[500],"exit_mode":"TP_ONLY"}
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            with self.assertRaisesRegex(RuntimeError,"simulated new TP failure"):
                live_engine.refresh_tp_only(api,trade,info,True,52000.0)
        self.assertTrue(any(str(x["algoId"])=="500" and x["orderType"]=="TAKE_PROFIT_MARKET"
                            for x in api.algos))
        self.assertTrue(any(str(x["algoId"])=="501" and x["orderType"]=="STOP_MARKET" for x in api.algos))
        self.assertEqual(api.deleted,[])
        self.assertEqual(trade["tp"],51000.0)

    def test_binance_minus_4130_falls_back_to_cancel_then_verified_quantity_tp(self):
        api=self.FakeAPI(post_errors=[
            'HTTP 400: {"code":-4130,"msg":"An open stop or take profit order with closePosition=true already exists."}'])
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":50000.0,
               "qty":0.02,"tp":51000.0,"tp_algo_id":500,"algo_ids":[500],"exit_mode":"TP_ONLY"}
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            new_id=live_engine.refresh_tp_only(api,trade,info,True,52000.0)
        self.assertEqual(new_id,502)
        self.assertEqual(api.deleted,["500"])
        self.assertFalse(any(str(x["algoId"])=="500" for x in api.algos))
        new=next(x for x in api.algos if str(x["algoId"])=="502")
        self.assertEqual(new["quantity"],"0.02")
        self.assertFalse(new["closePosition"])
        self.assertTrue(any(str(x["algoId"])=="501" and x["orderType"]=="STOP_MARKET" for x in api.algos))
        self.assertEqual(trade["tp"],52000.0)

    def test_minus_4130_replace_failure_restores_old_target_with_updated_quantity(self):
        api=self.FakeAPI(post_errors=[
            'HTTP 400: {"code":-4130,"msg":"An open stop or take profit order with closePosition=true already exists."}',
            "HTTP 503 simulated new quantity TP failure"])
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":50000.0,
               "qty":0.025,"tp":51000.0,"tp_algo_id":500,"algo_ids":[500],"exit_mode":"TP_ONLY"}
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            with self.assertRaisesRegex(RuntimeError,"已恢复旧止盈目标"):
                live_engine.refresh_tp_only(api,trade,info,True,52000.0)
        restored=[x for x in api.algos if x["orderType"]=="TAKE_PROFIT_MARKET"
                  and float(x["triggerPrice"])==51000.0]
        self.assertEqual(len(restored),1)
        self.assertEqual(restored[0]["quantity"],"0.025")
        self.assertEqual(trade["tp"],51000.0)
        self.assertEqual(trade["tp_algo_id"],restored[0]["algoId"])
        self.assertTrue(any(str(x["algoId"])=="501" and x["orderType"]=="STOP_MARKET" for x in api.algos))

    def test_manual_tp_and_manual_sl_are_never_cancelled_during_refresh(self):
        api=self.FakeAPI()
        api.algos=[{"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                    "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
                    "triggerPrice":"51500","algoId":900,"clientAlgoId":"MANUAL_TP",
                    "algoStatus":"NEW"},
                   {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                    "orderType":"STOP_MARKET","closePosition":True,
                    "triggerPrice":"45000","algoId":901,"clientAlgoId":"OWNER_MANUAL_SL",
                    "algoStatus":"NEW"}]
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG","entry":50000.0,
               "qty":0.02,"tp":51500.0,"tp_algo_id":None,"algo_ids":[],"exit_mode":"TP_ONLY"}
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            new_id=live_engine.refresh_tp_only(api,trade,info,True,52000.0)
        self.assertEqual(api.deleted,[])
        self.assertTrue(any(str(x["algoId"])=="900" and x["clientAlgoId"]=="MANUAL_TP" for x in api.algos))
        self.assertTrue(any(str(x["algoId"])=="901" and x["orderType"]=="STOP_MARKET" for x in api.algos))
        self.assertTrue(any(str(x["algoId"])==str(new_id) and x["clientAlgoId"].startswith("ZLTP_") for x in api.algos))

    def test_take_profit_matching_never_matches_stop_loss(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG"}
        fake=self.FakeAPI()
        matches=live_engine._matching_open_take_profit(fake,trade)
        self.assertEqual([x["algoId"] for x in matches],[500])


class HedgeRecoveryTests(unittest.TestCase):
    def test_reconstructs_hedge_long_only_with_matching_stop_and_tp(self):
        from recovery import reconstruct_owned_position
        p={"symbol":"BTCUSDC","positionSide":"LONG","positionAmt":"0.01","entryPrice":"100"}
        algos=[
            {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG","closePosition":"true",
             "orderType":"STOP_MARKET","triggerPrice":"95","algoId":11,
             "clientAlgoId":"ZLS_test","algoStatus":"NEW"},
            {"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG","closePosition":"true",
             "orderType":"TAKE_PROFIT_MARKET","triggerPrice":"110","algoId":12,
             "clientAlgoId":"ZLT_test","algoStatus":"NEW"}]
        restored=reconstruct_owned_position([p],algos,("BTCUSDC",))
        self.assertEqual(restored["positionSide"],"LONG")
        self.assertEqual(restored["side"],"BUY")
        self.assertEqual(restored["algo_ids"],[11,12])

    def test_rejects_hedge_recovery_when_protection_side_mismatches(self):
        from recovery import reconstruct_owned_position,ManualReviewRequired
        p={"symbol":"BTCUSDC","positionSide":"SHORT","positionAmt":"-0.01","entryPrice":"100"}
        algos=[
            {"symbol":"BTCUSDC","side":"BUY","positionSide":"BOTH","closePosition":"true",
             "orderType":"STOP_MARKET","triggerPrice":"105","algoId":11,
             "clientAlgoId":"ZLS_test","algoStatus":"NEW"},
            {"symbol":"BTCUSDC","side":"BUY","positionSide":"SHORT","closePosition":"true",
             "orderType":"TAKE_PROFIT_MARKET","triggerPrice":"90","algoId":12,
             "clientAlgoId":"ZLT_test","algoStatus":"NEW"}]
        with self.assertRaises(ManualReviewRequired):
            reconstruct_owned_position([p],algos,("BTCUSDC",))


class UncertainMarketOrderReconciliationTests(unittest.TestCase):
    class FakeAPI:
        def __init__(self, order=None, history=None, trades=None, positions=None,
                     open_orders=None, algos=None, submit_error=None):
            self.order=order
            self.history=history or []
            self.trades=trades or []
            self.position_rows=positions or []
            self.open_orders=open_orders or []
            self.algos=algos or []
            self.submit_error=submit_error
            self.submits=0
        def call(self,method,path,params=None,signed=False):
            if method=="POST" and path=="/fapi/v1/order":
                self.submits+=1
                if self.submit_error:
                    raise self.submit_error
                return {"status":"FILLED"}
            if path=="/fapi/v1/order":
                if self.order is not None:return self.order
                raise RuntimeError('Exchange error HTTP 400: {"code":-2013,"msg":"Order does not exist."}')
            if path=="/fapi/v1/allOrders":return self.history
            if path=="/fapi/v1/userTrades":return self.trades
            if path=="/fapi/v1/openOrders":return self.open_orders
            return {}
        def positions(self):return self.position_rows
        def algo_open(self,symbol):return self.algos

    def setUp(self):
        self.pending={"symbol":"BTCUSDC","clientId":"ZLF_TEST_ORDER_123",
                      "positionSide":"LONG","at":int(__import__("time").time())}

    def test_order_absent_everywhere_and_account_flat_is_definitively_not_accepted(self):
        api=self.FakeAPI()
        with patch.object(live_engine.time,"sleep",return_value=None):
            result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=2,retry_delay=0)
        self.assertEqual(result["decision"],"not_accepted")

    def test_filled_client_order_is_reconciled_as_execution_not_retried(self):
        api=self.FakeAPI(order={"status":"FILLED","executedQty":"0.01","clientOrderId":self.pending["clientId"]})
        result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=1)
        self.assertEqual(result["decision"],"filled")
        self.assertEqual(api.submits,0)

    def test_order_history_is_checked_when_direct_query_returns_minus_2013(self):
        api=self.FakeAPI(history=[{"status":"FILLED","executedQty":"0.01",
                                   "clientOrderId":self.pending["clientId"]}])
        result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=1)
        self.assertEqual(result["decision"],"filled")

    def test_nonterminal_order_remains_locked(self):
        api=self.FakeAPI(order={"status":"NEW","executedQty":"0"})
        result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=1)
        self.assertEqual(result["decision"],"uncertain")

    def test_recent_trade_prevents_clearing_pending_intent(self):
        api=self.FakeAPI(trades=[{"time":self.pending["at"]*1000+10,"qty":"0.01"}])
        result=live_engine.reconcile_uncertain_entry(api,self.pending,attempts=1)
        self.assertEqual(result["decision"],"uncertain")

    def test_submit_exception_clears_only_after_full_negative_reconciliation(self):
        api=self.FakeAPI(submit_error=RuntimeError("HTTP 503 transport timeout"))
        state=live_engine.blank()
        strategy={"symbol":"BTCUSDC","side":"BUY","price":100.0,"tp":101.0}
        with patch.object(live_engine,"persist",return_value=None):
            entered=live_engine.enter(api,state,strategy,1.0,{},True,30)
        self.assertFalse(entered)
        self.assertIsNone(state["pending"])
        self.assertFalse(state["halt"])
        self.assertEqual(api.submits,1)

    def test_binance_error_code_parser_recognizes_order_not_found(self):
        exc=RuntimeError('HTTP 400: {"code":-2013,"msg":"Order does not exist."}')
        self.assertEqual(live_engine._binance_error_code(exc),-2013)



class StaleManualExitLockRecoveryTests(unittest.TestCase):
    def test_clears_stale_runtime_lock_while_preserving_existing_position(self):
        state=live_engine.blank()
        state["halt"]=True
        state["halt_reason"]="Live cycle failure: RuntimeError"
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
            "qty":0.003,"entry":48979.9,"exit_mode":"MANUAL","algo_ids":[]
        }
        before=dict(state["live_positions"])
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_engine.live_control,"save_enabled") as disarm:
            recovered=live_engine.recover_stale_manual_exit_lock(state)
        self.assertTrue(recovered)
        self.assertFalse(state["halt"])
        self.assertIsNone(state["halt_reason"])
        self.assertEqual(state["live_positions"],before)
        self.assertEqual(state["halt_recovery_audit"][-1]["preservedPositionSlots"],["BTCUSDC:LONG"])
        save.assert_called_once_with(state)
        disarm.assert_called_once_with(False)

    def test_unresolved_pending_order_keeps_runtime_lock(self):
        state=live_engine.blank()
        state["halt"]=True
        state["halt_reason"]="Live cycle failure: RuntimeError: timeout"
        state["pending"]={"symbol":"BTCUSDC","clientId":"ZLF_PENDING","at":1}
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_engine.live_control,"save_enabled") as disarm:
            recovered=live_engine.recover_stale_manual_exit_lock(state)
        self.assertFalse(recovered)
        self.assertTrue(state["halt"])
        self.assertEqual(state["halt_reason"],"Live cycle failure: RuntimeError: timeout")
        save.assert_not_called()
        disarm.assert_not_called()

    def test_known_5m_cache_keyerror_recovers_only_after_tp_is_persistently_identified(self):
        state=live_engine.blank()
        state["halt"]=True
        state["halt_reason"]="Live cycle failure: KeyError: '5m'"
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
            "qty":0.002,"entry":50950.1,"exit_mode":"TP_ONLY",
            "tp":51500.0,"tp_algo_id":2000001838580012
        }
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_engine.live_control,"save_enabled") as disarm:
            recovered=live_engine.recover_stale_manual_exit_lock(state)
        self.assertTrue(recovered)
        self.assertFalse(state["halt"])
        self.assertIsNone(state["halt_reason"])
        self.assertEqual(state["live_positions"]["BTCUSDC:LONG"]["tp_algo_id"],2000001838580012)
        self.assertTrue(state["halt_recovery_audit"][-1]["exchangeOrdersUntouched"])
        self.assertTrue(state["halt_recovery_audit"][-1]["liveTradingSwitchRemainsOff"])
        save.assert_called_once_with(state)
        disarm.assert_called_once_with(False)

    def test_known_5m_cache_keyerror_does_not_recover_without_tp_identity(self):
        state=live_engine.blank()
        state["halt"]=True
        state["halt_reason"]="Live cycle failure: KeyError: '5m'"
        state["live_positions"]["BTCUSDC:LONG"]={
            "symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
            "qty":0.002,"entry":50950.1,"exit_mode":"TP_ONLY","tp_algo_id":None
        }
        with patch.object(live_engine,"persist") as save, \
             patch.object(live_engine.live_control,"save_enabled") as disarm:
            recovered=live_engine.recover_stale_manual_exit_lock(state)
        self.assertFalse(recovered)
        self.assertTrue(state["halt"])
        save.assert_not_called()
        disarm.assert_not_called()

    def test_unrelated_lock_reason_is_not_cleared(self):
        state=live_engine.blank()
        state["halt"]=True
        state["halt_reason"]="Kill file present"
        with patch.object(live_engine,"persist") as save:
            recovered=live_engine.recover_stale_manual_exit_lock(state)
        self.assertFalse(recovered)
        self.assertTrue(state["halt"])
        save.assert_not_called()


class ExistingTakeProfitRecoveryTests(unittest.TestCase):
    def test_reconcile_preserves_existing_legacy_tp_until_a_new_add(self):
        state=live_engine.blank()
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
               "qty":0.01,"entry":50000.0,"tp":51000.0,"tp_algo_id":500,
               "algo_ids":[500],"exit_mode":"TP_ONLY"}
        state["live_positions"]["BTCUSDC:LONG"]=trade
        old_tp={"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
                "triggerPrice":"51000","algoId":500,"clientAlgoId":"ZLTP_legacy",
                "algoStatus":"NEW"}
        manual_stop={"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                     "orderType":"STOP_MARKET","closePosition":True,
                     "triggerPrice":"45000","algoId":501,"clientAlgoId":"OWNER_SL",
                     "algoStatus":"NEW"}
        class Fake:
            def positions(self):
                return [{"symbol":"BTCUSDC","positionSide":"LONG",
                         "positionAmt":"0.01","entryPrice":"50000"}]
            def algo_open(self,symbol):return [old_tp,manual_stop]
            def call(self,*args,**kwargs):
                raise AssertionError("Restart reconciliation must not mutate existing orders")
        with patch.object(live_engine,"refresh_tp_only") as refresh, \
             patch.object(live_engine,"structural_take_profit") as structural, \
             patch.object(live_engine,"persist",return_value=None):
            unknown=live_engine.reconcile(Fake(),state,True)
        self.assertEqual(unknown,[])
        self.assertEqual(trade["tp_algo_id"],500)
        self.assertEqual(trade["tp"],51000.0)
        refresh.assert_not_called()
        structural.assert_not_called()

    def test_recovered_manual_tp_is_not_adopted_or_cancelled(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
               "entry":50000.0,"qty":0.01,"tp":50100.0,"algo_ids":[]}
        existing={"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                  "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
                  "triggerPrice":"51500.0","algoId":789,"clientAlgoId":"MANUAL_TP",
                  "algoStatus":"NEW"}
        class Fake:
            def __init__(self): self.algos=[existing]; self.deleted=[]
            def call(self,method,path,params=None,signed=False):
                if method=="POST" and path=="/fapi/v1/algoOrder":
                    row={**existing,"closePosition":False,"quantity":params["quantity"],
                         "triggerPrice":params["triggerPrice"],"algoId":790,
                         "clientAlgoId":params["clientAlgoId"]}
                    self.algos.append(row)
                    return {"algoId":790}
                if method=="DELETE":
                    self.deleted.append(str(params["algoId"]))
                    raise AssertionError("Manual TP must never be cancelled")
                raise AssertionError("Unexpected request")
            def algo_open(self,symbol): return list(self.algos)
        api=Fake()
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine.bot,"price_tick",side_effect=lambda x,info:str(x)):
            aid=live_engine.install_tp_only(api,trade,info,True)
        self.assertEqual(aid,790)
        self.assertEqual(trade["tp_algo_id"],790)
        self.assertTrue(any(str(x["algoId"])=="789" for x in api.algos))
        self.assertEqual(api.deleted,[])

    def test_minus_4130_reuses_only_matching_open_take_profit_without_cancel(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
               "entry":50000.0,"qty":0.01,"tp":50100.0,"algo_ids":[]}
        existing={"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                  "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
                  "triggerPrice":"50600.0","algoId":789,"clientAlgoId":"ZLTP_previous",
                  "algoStatus":"NEW"}
        class Fake:
            def __init__(self): self.posts=0; self.cancels=0
            def call(self,method,path,params=None,signed=False):
                if method=="POST" and path=="/fapi/v1/algoOrder":
                    self.posts+=1
                    raise RuntimeError('HTTP 400: {"code":-4130,"msg":"An open stop or take profit order already exists."}')
                if method=="DELETE": self.cancels+=1
                return {}
            def algo_open(self,symbol): return [existing]
        api=Fake()
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        aid=live_engine.install_tp_only(api,trade,info,True)
        self.assertEqual(aid,789)
        self.assertEqual(trade["tp"],50600.0)
        self.assertTrue(trade["tp_reused_existing"])
        self.assertEqual(trade["algo_ids"],[789])
        self.assertEqual(api.posts,0)
        self.assertEqual(api.cancels,0)

    def test_minus_4130_does_not_adopt_wrong_hedge_side_or_ambiguous_orders(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
               "entry":50000.0,"qty":0.01,"tp":50100.0,"algo_ids":[]}
        wrong={"symbol":"BTCUSDC","side":"SELL","positionSide":"SHORT",
               "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
               "triggerPrice":"50200.0","algoId":789,"algoStatus":"NEW"}
        class Fake:
            def call(self,method,path,params=None,signed=False):
                raise RuntimeError('HTTP 400: {"code":-4130}')
            def algo_open(self,symbol): return [wrong]
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},
                         {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with self.assertRaisesRegex(RuntimeError,"无法唯一识别"):
            live_engine.install_tp_only(Fake(),trade,info,True)

    def test_multiple_matching_take_profits_are_not_adopted(self):
        trade={"symbol":"BTCUSDC","side":"BUY","positionSide":"LONG",
               "entry":50000.0,"qty":0.01,"tp":50100.0,"algo_ids":[]}
        matching={"symbol":"BTCUSDC","side":"SELL","positionSide":"LONG",
                  "orderType":"TAKE_PROFIT_MARKET","closePosition":True,
                  "triggerPrice":"50200.0","algoId":789,"clientAlgoId":"ZLTP_first","algoStatus":"NEW"}
        class Fake:
            def call(self,method,path,params=None,signed=False):
                raise RuntimeError('HTTP 400: {"code":-4130}')
            def algo_open(self,symbol): return [matching,dict(matching,algoId=790)]
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"}]}
        with self.assertRaisesRegex(RuntimeError,"无法唯一识别"):
            live_engine.install_tp_only(Fake(),trade,info,True)



class TwelveCandleTakeProfitTests(unittest.TestCase):
    def test_structural_take_profit_uses_twelve_closed_hourly_candles(self):
        trade={"symbol":"BTCUSDC","side":"BUY","qty":0.01}
        api=MagicMock()
        api.candles.return_value=[]
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},{"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine,"_closed_klines",return_value=(list(range(12)),0)), \
             patch.object(live_engine,"_structural_target_1h",return_value=51000.0) as structure, \
             patch.object(live_engine,"minimum_net_profit_target",return_value=52000.0), \
             patch.object(live_engine,"_tp_price_tick",side_effect=lambda price,side,info:price), \
             patch.object(live_engine,"estimate_tp_net_profit",return_value=4.2):
            target,level=live_engine.structural_take_profit(api,trade,50000.0,info)
        structure.assert_called_once_with(list(range(12)),"BUY",50000.0,
                                          lookback=live_engine.TP_STRUCTURE_LOOKBACK_1H)
        self.assertEqual(live_engine.TP_STRUCTURE_LOOKBACK_1H,12)
        self.assertEqual(level,51000.0)
        self.assertEqual(target,52000.0)


    def test_long_structural_target_is_not_reduced_by_a_second_cost_buffer(self):
        trade={"symbol":"BTCUSDC","side":"BUY","qty":0.01}
        api=MagicMock()
        api.candles.return_value=[]
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},{"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine,"_closed_klines",return_value=(list(range(12)),0)), \
             patch.object(live_engine,"_structural_target_1h",return_value=51000.0), \
             patch.object(live_engine,"minimum_net_profit_target",return_value=50010.0), \
             patch.object(live_engine,"_tp_price_tick",side_effect=lambda price,side,info:price), \
             patch.object(live_engine,"estimate_tp_net_profit",return_value=4.2), \
             patch.object(live_engine.bot,"TAKER_FEE",0.001), \
             patch.object(live_engine.bot,"PAPER_SLIPPAGE",0.0005):
            target,structure=live_engine.structural_take_profit(api,trade,50000.0,info)
        self.assertEqual(structure,51000.0)
        self.assertEqual(target,51000.0)

    def test_short_structural_target_is_not_increased_by_a_second_cost_buffer(self):
        trade={"symbol":"BTCUSDC","side":"SELL","qty":0.01}
        api=MagicMock()
        api.candles.return_value=[]
        info={"filters":[{"filterType":"PRICE_FILTER","tickSize":"0.1"},{"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"}]}
        with patch.object(live_engine,"_closed_klines",return_value=(list(range(12)),0)), \
             patch.object(live_engine,"_structural_target_1h",return_value=49000.0), \
             patch.object(live_engine,"minimum_net_profit_target",return_value=49990.0), \
             patch.object(live_engine,"_tp_price_tick",side_effect=lambda price,side,info:price), \
             patch.object(live_engine,"estimate_tp_net_profit",return_value=4.2), \
             patch.object(live_engine.bot,"TAKER_FEE",0.001), \
             patch.object(live_engine.bot,"PAPER_SLIPPAGE",0.0005):
            target,structure=live_engine.structural_take_profit(api,trade,50000.0,info)
        self.assertEqual(structure,49000.0)
        self.assertEqual(target,49000.0)


    def test_post_fill_reuses_scanned_pivot_when_still_profitable(self):
        info={"filters":[
            {"filterType":"PRICE_FILTER","tickSize":"0.1"},
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
        ]}
        for side,structure in (("BUY",50100.0),("SELL",49900.0)):
            trade={"symbol":"BTCUSDC","side":side,"qty":0.01}
            api=MagicMock()
            with patch.object(live_engine,"_structural_target_1h",return_value=None) as scan:
                target,used=live_engine.structural_take_profit(
                    api,trade,50000.0,info,preferred_structure=structure)
            api.candles.assert_not_called()
            scan.assert_not_called()
            self.assertEqual(used,structure)
            self.assertGreaterEqual(trade["tp_estimated_net_profit_usdc"],
                                live_engine.minimum_net_profit_floor_usdc(50000.0,0.01,info))

    def test_invalid_scanned_pivot_is_replaced_only_by_new_confirmed_pivot(self):
        info={"filters":[
            {"filterType":"PRICE_FILTER","tickSize":"0.1"},
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
        ]}
        trade={"symbol":"BTCUSDC","side":"BUY","qty":0.01}
        api=MagicMock()
        api.candles.return_value=[]
        with patch.object(live_engine,"_closed_klines",return_value=(list(range(12)),0)), \
             patch.object(live_engine,"_structural_target_1h",return_value=50200.0) as scan:
            target,used=live_engine.structural_take_profit(
                api,trade,50000.0,info,preferred_structure=49900.0)
        api.candles.assert_called_once_with("BTCUSDC","1h",100)
        scan.assert_called_once()
        self.assertEqual(used,50200.0)
        self.assertGreater(target,50000.0)

    def test_missing_structural_pivot_uses_verified_minimum_net_profit_fallback(self):
        info={"filters":[
            {"filterType":"PRICE_FILTER","tickSize":"0.1"},
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
        ]}
        trade={"symbol":"BTCUSDC","side":"BUY","qty":0.01}
        api=MagicMock()
        api.candles.return_value=[]
        with patch.object(live_engine,"_closed_klines",return_value=(list(range(12)),0)), \
             patch.object(live_engine,"_structural_target_1h",return_value=None), \
             patch.object(live_engine,"minimum_net_profit_target",return_value=50150.0), \
             patch.object(live_engine,"_tp_price_tick",side_effect=lambda price,side,info:price), \
             patch.object(live_engine,"estimate_tp_net_profit",return_value=4.2):
            target,structure=live_engine.structural_take_profit(
                api,trade,50000.0,info,preferred_structure=49900.0)
        self.assertEqual(target,50150.0)
        self.assertIsNone(structure)
        self.assertEqual(trade["tp_structure_fallback"],"minimum_net_profit_floor")
        self.assertGreaterEqual(trade["tp_estimated_net_profit_usdc"],
                                live_engine.minimum_net_profit_floor_usdc(50000.0,0.01,info))

    def test_candle_api_failure_still_uses_verified_one_usdc_floor_for_both_sides(self):
        info={"filters":[
            {"filterType":"PRICE_FILTER","tickSize":"0.1"},
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
        ]}
        with patch.object(live_engine.bot,"TAKER_FEE",0.0005), \
             patch.object(live_engine.bot,"PAPER_SLIPPAGE",0.0002):
            for side in ("BUY","SELL"):
                trade={"symbol":"BTCUSDC","side":side,"qty":0.01}
                api=MagicMock()
                api.candles.side_effect=TimeoutError("simulated candle timeout")
                target,structure=live_engine.structural_take_profit(
                    api,trade,50000.0,info)
                self.assertIsNone(structure)
                self.assertGreaterEqual(
                    live_engine.estimate_tp_net_profit(side,50000.0,0.01,target,info),
                    live_engine.minimum_net_profit_floor_usdc(50000.0,0.01,info))
                self.assertEqual(trade["tp_structure_fallback"],"minimum_net_profit_floor")
                self.assertEqual(
                    trade["tp_structure_fallback_reason"],"structure_lookup_error:TimeoutError")
                if side=="BUY":
                    self.assertGreater(target,50000.0)
                else:
                    self.assertLess(target,50000.0)

    def test_preview_and_post_fill_use_identical_long_short_cost_calculation(self):
        info={"filters":[
            {"filterType":"PRICE_FILTER","tickSize":"0.1"},
            {"filterType":"MARKET_LOT_SIZE","stepSize":"0.001","minQty":"0.001"},
        ]}
        api=MagicMock()
        api.candles.return_value=[]
        with patch.object(live_engine.bot,"TAKER_FEE",0.0005), \
             patch.object(live_engine.bot,"PAPER_SLIPPAGE",0.0002):
            for side,structure in (("BUY",50050.0),("SELL",49950.0)):
                preview=live_engine.estimate_structural_take_profit(
                    side,50000.0,0.01,structure,info)
                self.assertTrue(preview["floor_adjusted"])
                self.assertGreaterEqual(preview["estimated_net_profit_usdc"],
                                    live_engine.minimum_net_profit_floor_usdc(50000.0,0.01,info))
                trade={"symbol":"BTCUSDC","side":side,"qty":0.01}
                with patch.object(live_engine,"_closed_klines",return_value=(list(range(12)),0)), \
                     patch.object(live_engine,"_structural_target_1h",return_value=structure):
                    actual_target,actual_structure=live_engine.structural_take_profit(
                        api,trade,50000.0,info)
                self.assertEqual(actual_structure,structure)
                self.assertEqual(actual_target,preview["target"])
                self.assertEqual(trade["tp_estimated_net_profit_usdc"],preview["estimated_net_profit_usdc"])
                self.assertEqual(trade["tp_floor_adjusted"],preview["floor_adjusted"])


class SignalConsumptionTests(unittest.TestCase):
    def test_signal_is_not_consumed_when_directional_add_gate_blocks_it(self):
        state=live_engine.blank()
        slot="BTCUSDC:LONG"
        key="BTCUSDC-LONG-12345"
        self.assertFalse(live_engine.claim_signal_for_entry(state,slot,key,False))
        self.assertNotIn(slot,state["last_signals"])
        self.assertTrue(live_engine.claim_signal_for_entry(state,slot,key,True))
        self.assertEqual(state["last_signals"][slot],key)
        self.assertFalse(live_engine.claim_signal_for_entry(state,slot,key,True))


class AddEntryV2SignalAndAuditTests(unittest.TestCase):
    def test_strategy_signal_requires_fresh_closed_15m_setup_and_5m_timing_candle(self):
        now=1_800_000_000_000
        timing={"timing_candle_open":now-5*60*1000}
        self.assertTrue(live_engine.add_entry_signal_is_fresh({"candle_close":now-15*60*1000,**timing},now))
        self.assertTrue(live_engine.add_entry_signal_is_fresh({"candle_close":now-16*60*1000,**timing},now))
        self.assertFalse(live_engine.add_entry_signal_is_fresh({"candle_close":now-31*60*1000-1,**timing},now))
        self.assertTrue(live_engine.add_entry_signal_is_fresh({"candle_close":now-30*60*1000,**timing},now))
        self.assertFalse(live_engine.add_entry_signal_is_fresh({"candle_close":now-14*60*1000,**timing},now))
        self.assertFalse(live_engine.add_entry_signal_is_fresh({"candle_close":now+1,**timing},now))
        self.assertFalse(live_engine.add_entry_signal_is_fresh({"candle_close":now-15*60*1000},now))
        self.assertFalse(live_engine.add_entry_signal_is_fresh({"candle_close":now-15*60*1000,
            "timing_candle_open":now-12*60*1000},now))
        self.assertFalse(live_engine.add_entry_signal_is_fresh({"candle_close":now-15*60*1000,
            "timing_candle_open":now+1},now))
        self.assertFalse(live_engine.add_entry_signal_is_fresh({},now))

    def test_add_entry_state_events_are_deduplicated_per_signal_and_capped(self):
        state=live_engine.blank()
        trade={"side":"BUY","positionSide":"LONG","entry":90000.0,
               "entry_orders":[{"price":90000.0,"qty":0.01}]}
        self.assertTrue(live_engine.record_add_entry_event(
            state,"READY","BTCUSDC:LONG",trade,signalKey="signal-1"))
        self.assertFalse(live_engine.record_add_entry_event(
            state,"READY","BTCUSDC:LONG",trade,signalKey="signal-1"))
        for index in range(110):
            live_engine.record_add_entry_event(state,"DISTANCE_TRIGGERED","BTCUSDC:LONG",trade,
                                               signalKey=f"distance-{index}")
        self.assertEqual(len(state["add_entry_history"]),100)
        self.assertEqual(state["add_entry_history"][-1]["signalKey"],"distance-109")

    def test_atr_reference_is_unavailable_without_closed_hourly_history(self):
        result=live_engine.add_entry_volatility_reference([],50000.0,now_ms=1_800_000_000_000)
        self.assertFalse(result["available"])
        self.assertTrue(result["reason"])


class AddEntryLifecycleEntryNumberTests(unittest.TestCase):
    def test_lifecycle_event_can_report_next_attempted_entry_number(self):
        state=live_engine.blank()
        trade={"side":"BUY","positionSide":"LONG","entry":90000.0,
               "entry_orders":[{"price":90000.0,"qty":0.01}]}
        live_engine.record_add_entry_event(state,"READY","BTCUSDC:LONG",trade,
                                           signalKey="signal-next",entryCount=2)
        self.assertEqual(state["add_entry_history"][-1]["entryCount"],2)


