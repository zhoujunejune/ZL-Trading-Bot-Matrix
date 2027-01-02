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

    def test_tp_reconcile_failure_blocks_only_that_direction_without_global_halt(self):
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
        self.assertIn(slot, state["tp_entry_blocks"])
        self.assertFalse(trade["tp_exchange_verified"])

    def test_stale_tp_lock_is_cleared_only_after_direction_is_verified_or_blocked(self):
        slot = "BTCUSDC:LONG"
        state = live_engine.blank()
        state["halt"] = True
        state["halt_reason"] = "TP-only order missing: TypeError"
        state["live_positions"][slot] = long_trade(tp_exchange_verified=False)
        state["tp_entry_blocks"][slot] = {"reason": "TypeError: temporary decode failure"}
        with patch.object(live_engine, "persist"), \
             patch.object(live_engine.live_control, "save_enabled") as save_enabled, \
             patch.object(live_engine.bot, "log"):
            recovered = live_engine.recover_stale_manual_exit_lock(state)
        self.assertTrue(recovered)
        self.assertFalse(state["halt"])
        self.assertIsNone(state["halt_reason"])
        save_enabled.assert_called_once_with(False)

    def test_pending_market_order_prevents_stale_tp_lock_recovery(self):
        slot = "BTCUSDC:LONG"
        state = live_engine.blank()
        state["halt"] = True
        state["halt_reason"] = "TP-only order missing: TypeError"
        state["pending"] = {"clientId": "ZLF_PENDING"}
        state["live_positions"][slot] = long_trade(tp_exchange_verified=False)
        state["tp_entry_blocks"][slot] = {"reason": "TypeError: temporary decode failure"}
        with patch.object(live_engine, "persist") as persist:
            recovered = live_engine.recover_stale_manual_exit_lock(state)
        self.assertFalse(recovered)
        self.assertTrue(state["halt"])
        persist.assert_not_called()

    def test_blocked_long_does_not_block_short_direction(self):
        state = live_engine.blank()
        state["tp_entry_blocks"]["BTCUSDC:LONG"] = {"reason": "TP not verified"}
        self.assertIsNotNone(live_engine.tp_entry_block_reason(state, "BTCUSDC:LONG"))
        self.assertIsNone(live_engine.tp_entry_block_reason(state, "BTCUSDC:SHORT"))


if __name__ == "__main__":
    unittest.main()
