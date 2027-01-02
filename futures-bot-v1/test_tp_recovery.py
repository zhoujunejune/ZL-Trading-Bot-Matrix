import unittest
from unittest.mock import patch

import live_engine


INFO = {
    "symbol": "BTCUSDC",
    "filters": [
        {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
        {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
        {"filterType": "PRICE_FILTER", "tickSize": "0.1"},
    ],
}


class FakeTPApi:
    def __init__(self, orders=None, fail_algo=False):
        self.orders = list(orders or [])
        self.fail_algo = fail_algo
        self.next_id = 9001
        self.posts = 0

    def algo_open(self, symbol):
        if self.fail_algo:
            raise TypeError("simulated malformed algorithm-order response")
        return [dict(row) for row in self.orders if row.get("symbol") == symbol]

    def candles(self, symbol, interval, limit=100):
        return []

    def positions(self):
        return []

    def info(self):
        return {"BTCUSDC": INFO}

    def call(self, method, path, params=None, signed=False):
        params = dict(params or {})
        if method == "POST" and path == "/fapi/v1/algoOrder":
            self.posts += 1
            row = {
                **params,
                "algoId": self.next_id,
                "symbol": params["symbol"],
                "algoStatus": "NEW",
            }
            self.next_id += 1
            self.orders.append(row)
            return {"algoId": row["algoId"]}
        if method == "DELETE" and path == "/fapi/v1/algoOrder":
            self.orders = [x for x in self.orders if str(x.get("algoId")) != str(params.get("algoId"))]
            return {}
        raise AssertionError("Unexpected API call: %s %s" % (method, path))


def long_trade(**extra):
    trade = {
        "symbol": "BTCUSDC",
        "side": "BUY",
        "positionSide": "LONG",
        "qty": 0.001,
        "entry": 50000.0,
        "tp": None,
        "exit_mode": "TP_ONLY",
        "algo_ids": [],
        "tp_algo_id": None,
        "entry_orders": [{"qty": 0.001, "price": 50000.0}],
    }
    trade.update(extra)
    return trade


class TPRecoveryTests(unittest.TestCase):
    def test_missing_tp_target_is_rebuilt_from_profit_floor_not_float_none(self):
        api = FakeTPApi()
        trade = long_trade()
        with patch.object(live_engine.bot, "log"):
            algo_id = live_engine.install_tp_only(api, trade, INFO, True)
        self.assertIsNotNone(algo_id)
        self.assertGreater(trade["tp"], trade["entry"])
        self.assertEqual(trade["tp_structure_fallback"], "minimum_net_profit_floor")
        self.assertEqual(trade["tp_algo_id"], algo_id)
        self.assertEqual(len(api.orders), 1)
        self.assertEqual(api.posts, 1)

    def test_existing_bot_tp_is_adopted_even_when_local_tp_fields_are_empty(self):
        existing = {
            "algoId": 7001,
            "clientAlgoId": "ZLTP_existing",
            "symbol": "BTCUSDC",
            "side": "SELL",
            "positionSide": "LONG",
            "type": "TAKE_PROFIT_MARKET",
            "quantity": "0.001",
            "triggerPrice": "50600.0",
            "closePosition": False,
            "algoStatus": "NEW",
        }
        api = FakeTPApi([existing])
        trade = long_trade()
        algo_id = live_engine.install_tp_only(api, trade, INFO, True)
        self.assertEqual(algo_id, 7001)
        self.assertEqual(trade["tp"], 50600.0)
        self.assertEqual(trade["tp_algo_id"], 7001)
        self.assertEqual(api.posts, 0)

    def test_malformed_algo_quantity_does_not_raise_type_error(self):
        malformed = {
            "algoId": 7002,
            "clientAlgoId": "ZLTP_malformed",
            "symbol": "BTCUSDC",
            "side": "SELL",
            "positionSide": "LONG",
            "type": "TAKE_PROFIT_MARKET",
            "quantity": {"not": "numeric"},
            "triggerPrice": "50600.0",
            "algoStatus": "NEW",
        }
        api = FakeTPApi([malformed])
        matches = live_engine._matching_open_take_profit(api, long_trade())
        self.assertEqual(matches, [])

    def test_tp_reconcile_failure_is_nonblocking_without_global_halt(self):
        state = live_engine.blank()
        trade = long_trade()
        slot = "BTCUSDC:LONG"
        state["live_positions"][slot] = trade
        api = FakeTPApi(fail_algo=True)
        actual = [{
            "symbol": "BTCUSDC",
            "positionSide": "LONG",
            "positionAmt": "0.001",
            "entryPrice": "50000.0",
        }]
        with patch.object(live_engine, "persist"), patch.object(live_engine.bot, "log"):
            unknown = live_engine.reconcile(api, state, True, actual)
        self.assertEqual(unknown, [])
        self.assertFalse(state["halt"])
        self.assertNotIn("tp_entry_blocks",state)
        self.assertIsNotNone(trade.get("tp_recovery_error"))
        self.assertFalse(trade["tp_exchange_verified"])

    def test_stale_tp_lock_is_cleared_only_after_direction_is_verified_or_blocked(self):
        slot = "BTCUSDC:LONG"
        state = live_engine.blank()
        state["halt"] = True
        state["halt_reason"] = "TP-only order missing: TypeError"
        state["live_positions"][slot] = long_trade(tp_exchange_verified=False)
        state["tp_entry_blocks"] = {slot: {"reason": "TypeError: temporary decode failure"}}
        with patch.object(live_engine, "persist"), \
             patch.object(live_engine.live_control, "save_enabled") as save_enabled, \
             patch.object(live_engine.bot, "log"):
            recovered = live_engine.recover_stale_manual_exit_lock(state)
        self.assertTrue(recovered)
        self.assertFalse(state["halt"])
        self.assertIsNone(state["halt_reason"])
        save_enabled.assert_not_called()

    def test_pending_market_order_prevents_stale_tp_lock_recovery(self):
        slot = "BTCUSDC:LONG"
        state = live_engine.blank()
        state["halt"] = True
        state["halt_reason"] = "TP-only order missing: TypeError"
        state["pending"] = {"clientId": "ZLF_PENDING"}
        state["live_positions"][slot] = long_trade(tp_exchange_verified=False)
        state["tp_entry_blocks"] = {slot: {"reason": "TypeError: temporary decode failure"}}
        with patch.object(live_engine, "persist") as persist:
            recovered = live_engine.recover_stale_manual_exit_lock(state)
        self.assertFalse(recovered)
        self.assertTrue(state["halt"])
        persist.assert_not_called()

    def test_tp_management_error_never_creates_direction_entry_block(self):
        state=live_engine.blank()
        slot="BTCUSDC:LONG"
        trade=long_trade()
        state["live_positions"][slot]=trade
        with patch.object(live_engine,"persist"), patch.object(live_engine.bot,"log"):
            live_engine.record_tp_management_issue(state,slot,trade,RuntimeError("simulated TP failure"))
        self.assertNotIn("tp_entry_blocks",state)
        self.assertFalse(state["halt"])
        self.assertIsNotNone(trade.get("tp_recovery_error"))




class BalancedTPV2PolicyTests(unittest.TestCase):
    @staticmethod
    def candle(high,low,close,stamp):
        return [stamp,close,high,low,close,1,stamp+899999,0,0,0,0,0]

    def test_five_closed_15m_candle_pivot(self):
        now=10_000_000
        rows=[
            self.candle(50200,49800,50000,now-7_000_000),
            self.candle(50300,49900,50100,now-6_000_000),
            self.candle(50600,50000,50400,now-5_000_000),
            self.candle(50400,49950,50100,now-4_000_000),
            self.candle(50300,49850,50050,now-3_000_000),
        ]
        self.assertEqual(live_engine._structural_target_15m(rows,"BUY",50000,now_ms=now),50600)

    def test_forming_candle_excluded_from_pivot(self):
        now=10_000_000
        rows=[
            self.candle(50200,49800,50000,now-7_000_000),
            self.candle(50300,49900,50100,now-6_000_000),
            self.candle(50600,50000,50400,now-5_000_000),
            self.candle(50400,49950,50100,now-4_000_000),
            self.candle(50300,49850,50050,now-3_000_000),
            self.candle(51000,49700,50800,now),
        ]
        self.assertEqual(live_engine._structural_target_15m(rows,"BUY",50000,now_ms=now),50600)

    def test_two_close_structure_weakness_for_long_and_short(self):
        now=20_000_000
        longs=[
            self.candle(50500,49000,50000,now-8_000_000),
            self.candle(50400,49100,50000,now-7_000_000),
            self.candle(50300,49200,50000,now-6_000_000),
            self.candle(50400,49050,50000,now-5_000_000),
            self.candle(50300,49020,50000,now-4_000_000),
            self.candle(49500,48900,48950,now-3_000_000),
            self.candle(49400,48800,48900,now-2_000_000),
        ]
        self.assertTrue(live_engine._tp_structure_weakening(longs,"BUY",now_ms=now)["weak"])
        longs[-1][4]=49010
        self.assertFalse(live_engine._tp_structure_weakening(longs,"BUY",now_ms=now)["weak"])
        shorts=[
            self.candle(51000,49500,50000,now-8_000_000),
            self.candle(50900,49600,50000,now-7_000_000),
            self.candle(50800,49700,50000,now-6_000_000),
            self.candle(50950,49650,50000,now-5_000_000),
            self.candle(50980,49680,50000,now-4_000_000),
            self.candle(51100,50500,51050,now-3_000_000),
            self.candle(51200,50600,51100,now-2_000_000),
        ]
        self.assertTrue(live_engine._tp_structure_weakening(shorts,"SELL",now_ms=now)["weak"])

    def test_net_floor_is_point_six_percent_of_entry_notional(self):
        self.assertAlmostEqual(live_engine.minimum_net_profit_floor_usdc(50000,0.001,INFO),0.3,places=8)

    def test_early_profit_buffer_not_available_while_position_is_losing(self):
        target,detail=live_engine.early_profit_buffer_target("BUY",50000,0.001,49900,INFO)
        self.assertIsNone(target)
        self.assertFalse(detail["available"])

    def test_first_entry_timestamp_does_not_reset_after_add(self):
        trade=long_trade(opened_at_ms=None,entry_orders=[
            {"qty":0.001,"price":50000,"atMs":1_700_000_000_000},
            {"qty":0.001,"price":49000,"atMs":1_700_000_600_000},
        ])
        self.assertEqual(live_engine._position_opened_at_ms(trade),1_700_000_000_000)

    def test_review_schedule_30m_60m_and_each_new_15m_close(self):
        trade={}
        self.assertIsNone(live_engine._tp_review_stage(trade,29*60*1000,1))
        self.assertEqual(live_engine._tp_review_stage(trade,30*60*1000,1),"30m")
        trade["tp_review_30m_done"]=True
        self.assertIsNone(live_engine._tp_review_stage(trade,45*60*1000,1))
        self.assertEqual(live_engine._tp_review_stage(trade,60*60*1000,1),"60m")
        trade["tp_review_60m_done"]=True
        trade["tp_last_reviewed_15m_close_ms"]=100
        self.assertIsNone(live_engine._tp_review_stage(trade,61*60*1000,100))
        self.assertEqual(live_engine._tp_review_stage(trade,61*60*1000,101),"15m")


if __name__ == "__main__":
    unittest.main()


class PendingEntryRecoveryTests(unittest.TestCase):
    def test_position_snapshot_retries_before_declaring_visibility_delayed(self):
        class SequenceApi:
            def __init__(self):
                self.calls = 0
            def positions(self):
                self.calls += 1
                if self.calls < 3:
                    return []
                return [{"symbol":"BTCUSDC","positionSide":"LONG",
                         "positionAmt":"0.002","entryPrice":"49500"}]
        api = SequenceApi()
        with patch.object(live_engine.time, "sleep"):
            position = live_engine._wait_for_exchange_position(api,"BTCUSDC","LONG",
                                                               attempts=4,retry_delay=0)
        self.assertIsNotNone(position)
        self.assertEqual(api.calls,3)

    def test_filled_pending_without_visible_position_remains_quarantined_not_halted(self):
        state = live_engine.blank()
        state["pending"] = {"symbol":"BTCUSDC","positionSide":"LONG","side":"BUY",
                            "clientId":"ZLF_pending","requestedQty":"0.001"}
        resolution = {"decision":"filled","order":{"orderId":77,"side":"BUY",
                      "executedQty":"0.001","avgPrice":"50000"}}
        with patch.object(live_engine,"reconcile_uncertain_entry",return_value=resolution), \
             patch.object(live_engine,"_wait_for_exchange_position",return_value=None), \
             patch.object(live_engine.bot,"log"):
            result = live_engine.recover_pending_entry(FakeTPApi(),state,True)
        self.assertEqual(result,"waiting")
        self.assertIsNotNone(state["pending"])
        self.assertFalse(state["halt"])

    def test_filled_pending_add_is_recorded_and_tp_failure_is_directional(self):
        state = live_engine.blank()
        slot = "BTCUSDC:LONG"
        prior = long_trade(tp=50600.0,
                           entry_orders=[{"orderId":11,"clientOrderId":"ZLF_first",
                                          "qty":0.001,"price":50000.0}])
        state["live_positions"][slot] = prior
        state["pending"] = {"symbol":"BTCUSDC","positionSide":"LONG","side":"BUY",
            "clientId":"ZLF_add2","requestedQty":"0.001","entryType":"ADD",
            "requestedPrice":49000.0}
        resolution = {"decision":"filled","order":{"orderId":12,"side":"BUY",
                      "executedQty":"0.001","avgPrice":"49000"}}
        position = {"symbol":"BTCUSDC","positionSide":"LONG",
                    "positionAmt":"0.002","entryPrice":"49500"}
        api = FakeTPApi(fail_algo=True)
        with patch.object(live_engine,"reconcile_uncertain_entry",return_value=resolution), \
             patch.object(live_engine,"_wait_for_exchange_position",return_value=position), \
             patch.object(live_engine,"persist"), \
             patch.object(live_engine.bot,"log"):
            result = live_engine.recover_pending_entry(api,state,True)
        self.assertEqual(result,"recovered")
        self.assertIsNone(state["pending"])
        self.assertEqual(live_engine.entry_count(prior),2)
        self.assertAlmostEqual(prior["qty"],0.002)
        self.assertAlmostEqual(prior["entry"],49500)
        self.assertNotIn("tp_entry_blocks",state)
        self.assertIsNotNone(prior.get("tp_recovery_error"))
        self.assertFalse(prior["tp_exchange_verified"])
        self.assertFalse(state["halt"])

    def test_confirmed_not_accepted_pending_is_cleared_without_halt(self):
        state = live_engine.blank()
        state["pending"] = {"symbol":"BTCUSDC","positionSide":"LONG",
                            "clientId":"ZLF_not_accepted"}
        with patch.object(live_engine,"reconcile_uncertain_entry",
                          return_value={"decision":"not_accepted","reason":"no order or side effects"}), \
             patch.object(live_engine,"persist"), patch.object(live_engine.bot,"log"):
            result = live_engine.recover_pending_entry(FakeTPApi(),state,True)
        self.assertEqual(result,"cleared")
        self.assertIsNone(state["pending"])
        self.assertFalse(state["halt"])

    def test_pending_uncertain_outcome_remains_blocked_without_global_halt(self):
        state = live_engine.blank()
        state["pending"] = {"symbol":"BTCUSDC","positionSide":"LONG",
                            "clientId":"ZLF_unknown"}
        with patch.object(live_engine,"reconcile_uncertain_entry",
                          return_value={"decision":"uncertain","reason":"order query unavailable"}), \
             patch.object(live_engine.bot,"log"):
            result = live_engine.recover_pending_entry(FakeTPApi(),state,True)
        self.assertEqual(result,"waiting")
        self.assertIsNotNone(state["pending"])
        self.assertFalse(state["halt"])

    def test_tick_does_not_scan_or_submit_while_pending_order_is_unresolved(self):
        state = live_engine.blank()
        state["pending"] = {"clientId":"ZLF_pending"}
        api = unittest.mock.Mock()
        with patch.object(live_engine,"read_control",return_value={"leverage":30}), \
             patch.object(live_engine.live_control,"read",return_value={"enabled":False}), \
             patch.object(live_engine.bot,"KILL_FILE") as kill_file, \
             patch.object(live_engine,"recover_pending_entry",return_value="waiting"), \
             patch.object(live_engine,"persist"):
            kill_file.exists.return_value = False
            live_engine.tick(api,state,True)
        api.positions.assert_not_called()
        self.assertEqual(state["last_scan"]["status"],"WAIT")
        self.assertTrue(state["pending"])
