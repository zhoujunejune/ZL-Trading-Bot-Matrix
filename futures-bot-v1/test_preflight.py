"""Preflight regression tests: paper mode ignores live-account-only blockers."""
import os
import unittest
from unittest.mock import patch

import preflight


class FakeAPI:
    def __init__(self, positions=None, hedge=True):
        self._positions = positions or []
        self.hedge = hedge
        self.calls = []

    def server_time(self):
        self.calls.append(("server_time", None))

    def call(self, method, path, params=None, signed=False):
        self.calls.append((path, params))
        if path == "/fapi/v3/balance":
            return [{"asset": "USDT", "balance": "100", "availableBalance": "90"}]
        if path == "/fapi/v1/positionSide/dual":
            return {"dualSidePosition": self.hedge}
        if path == "/fapi/v1/openAlgoOrders":
            return []
        if path == "/fapi/v1/order/test":
            return {"ok": True}
        raise AssertionError("Unexpected API path: " + path)

    def positions(self):
        self.calls.append(("positions", None))
        return self._positions

    def algo_open(self, symbol):
        self.calls.append(("algo_open", symbol))
        return []


class PreflightModeTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "BINANCE_API_KEY": "test-key",
            "BINANCE_API_SECRET": "test-secret",
            "MODE": "paper",
        })
        self.env.start()
        self.cooldown = patch.object(preflight, "seconds_until_binance_retry", return_value=0)
        self.cooldown.start()
        self.retry = patch.object(preflight, "BINANCE_RETRY_NOT_BEFORE_UTC", "")
        self.retry.start()

    def tearDown(self):
        self.retry.stop()
        self.cooldown.stop()
        self.env.stop()

    def test_paper_mode_without_credentials_is_not_blocked(self):
        with patch.dict(os.environ, {"BINANCE_API_KEY": "", "BINANCE_API_SECRET": ""}):
            result = preflight.assess(mode="paper")
        self.assertIsNone(result["blocker"])
        self.assertEqual(result["accountView"], "credentials_not_configured")

    def test_paper_mode_ignores_existing_positions_and_hedge_mode(self):
        api = FakeAPI(positions=[{
            "symbol": "BTCUSDC", "positionSide": "LONG", "positionAmt": "0.01"
        }], hedge=True)
        result = preflight.assess(api=api, allow_trade_test=True, mode="paper")
        self.assertIsNone(result["blocker"])
        self.assertEqual(result["accountPositionCount"], 1)
        self.assertTrue(result["hedgeMode"])
        self.assertFalse(result["tradePermissionTested"])
        self.assertFalse(any(path == "/fapi/v1/order/test" for path, _ in api.calls))

    def test_live_hedge_mode_is_supported_and_test_order_uses_long_side(self):
        api = FakeAPI(positions=[], hedge=True)
        result = preflight.assess(api=api, allow_trade_test=True, mode="live")
        self.assertTrue(result["authenticated"])
        self.assertTrue(result["hedgeMode"])
        self.assertTrue(result["tradePermissionTested"])
        test_calls = [params for path, params in api.calls if path == "/fapi/v1/order/test"]
        self.assertEqual(len(test_calls), 1)
        self.assertEqual(test_calls[0]["positionSide"], "LONG")

    def test_live_mode_still_blocks_existing_account_positions(self):
        api = FakeAPI(positions=[{
            "symbol": "ETHUSDT", "positionSide": "BOTH", "positionAmt": "0.2"
        }], hedge=False)
        result = preflight.assess(api=api, mode="live")
        self.assertEqual(result["blocker"], "existing_account_positions")


if __name__ == "__main__":
    unittest.main()
