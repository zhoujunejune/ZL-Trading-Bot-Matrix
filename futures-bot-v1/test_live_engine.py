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
