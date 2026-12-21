import unittest
from unittest.mock import patch
import datetime as dt

import live_engine


class CycleFailureTests(unittest.TestCase):
    def test_cycle_error_is_diagnostic_not_a_global_lock(self):
        state={"halt":False,"halt_reason":None,"last_scan":{"status":"READY"}}
        with patch.object(live_engine,"persist") as persist, \
             patch.object(live_engine.bot,"log") as log:
            reason=live_engine.record_cycle_error(
                state,TimeoutError("Binance request timed out"))
        self.assertIn("TimeoutError",reason)
        self.assertFalse(state["halt"])
        self.assertIsNone(state["halt_reason"])
        self.assertEqual(state["last_scan"]["status"],"WAIT")
        self.assertIn("等待下一轮重试",state["last_scan"]["reason"])
        self.assertIn("last_cycle_error",state)
        persist.assert_called_once()
        log.assert_called_once()
        
    def test_cycle_error_does_not_clear_or_change_existing_halt_state(self):
        state={"halt":True,"halt_reason":"explicit unresolved order state","last_scan":{}}
        with patch.object(live_engine,"persist"), patch.object(live_engine.bot,"log"):
            live_engine.record_cycle_error(state,TimeoutError("timeout"))
        self.assertTrue(state["halt"])
        self.assertEqual(state["halt_reason"],"explicit unresolved order state")


if __name__=="__main__":
    unittest.main()

class LegacyHaltMigrationTests(unittest.TestCase):
    def test_transient_cycle_timeout_lock_is_cleared_without_touching_positions(self):
        position={"symbol":"BTCUSDC","side":"SELL","qty":0.008,"entry":44840.05,
                  "tp_algo_id":2000001911736993,"exit_mode":"TP_ONLY"}
        state={"halt":True,
               "halt_reason":"Live cycle failure: ReadTimeout: fapi.binance.com timed out",
               "pending":None,
               "live_positions":{"BTCUSDC:SHORT":position},
               "last_scan":{"status":"WAIT"}}
        with patch.object(live_engine,"persist") as persist, \
             patch.object(live_engine.bot,"log") as log:
            cleared=live_engine.clear_legacy_transient_cycle_halt(state)
        self.assertTrue(cleared)
        self.assertFalse(state["halt"])
        self.assertIsNone(state["halt_reason"])
        self.assertEqual(state["live_positions"]["BTCUSDC:SHORT"],position)
        self.assertEqual(state["halt_recovery_audit"][-1]["pendingOrder"],False)
        self.assertTrue(state["halt_recovery_audit"][-1]["positionsAndExchangeOrdersUntouched"])
        persist.assert_called_once()
        log.assert_called_once()

    def test_unresolved_pending_order_is_never_cleared_by_legacy_migration(self):
        state={"halt":True,"halt_reason":"Live cycle failure: ReadTimeout",
               "pending":{"clientId":"ZL_ENTRY_PENDING"},"live_positions":{}}
        with patch.object(live_engine,"persist") as persist:
            cleared=live_engine.clear_legacy_transient_cycle_halt(state)
        self.assertFalse(cleared)
        self.assertTrue(state["halt"])
        self.assertEqual(state["pending"]["clientId"],"ZL_ENTRY_PENDING")
        persist.assert_not_called()

    def test_non_transient_halt_reason_is_not_cleared(self):
        state={"halt":True,"halt_reason":"Uncertain market entry; manual review required",
               "pending":None,"live_positions":{}}
        with patch.object(live_engine,"persist") as persist:
            cleared=live_engine.clear_legacy_transient_cycle_halt(state)
        self.assertFalse(cleared)
        self.assertTrue(state["halt"])
        persist.assert_not_called()
