import unittest

from add_entry_replay import replay_add_entry_gate


class AddEntryReplayTests(unittest.TestCase):
    def test_long_second_add_requires_strict_distance_and_same_direction_signal(self):
        result = replay_add_entry_gate([
            {"timestamp": 1, "price": 94000, "signal_side": "BUY"},
            {"timestamp": 2, "price": 93999, "signal_side": "SELL"},
            {"timestamp": 3, "price": 95000, "signal_side": "BUY"},
        ], 100000, "BUY")
        self.assertEqual(result["entry_count"], 2)
        self.assertEqual(result["fills"][1]["price"], 95000)
        self.assertEqual(result["events"][0]["event"], "DISTANCE_TRIGGERED")
        self.assertEqual(result["events"][1]["event"], "FILLED")

    def test_short_third_add_uses_weighted_average_after_two_fills(self):
        result = replay_add_entry_gate([
            {"timestamp": 1, "price": 106001, "signal_side": "SELL"},
            {"timestamp": 2, "price": 114002, "signal_side": "SELL"},
        ], 100000, "SELL")
        self.assertEqual(result["entry_count"], 3)
        self.assertAlmostEqual(result["weighted_average"], (100000+106001+114002)/3)
        self.assertFalse(result["awaiting_signal"])

    def test_threshold_is_strict_and_does_not_fill_without_matching_signal(self):
        result = replay_add_entry_gate([
            {"timestamp": 1, "price": 94000, "signal_side": "BUY"},
            {"timestamp": 2, "price": 93999, "signal_side": "SELL"},
        ], 100000, "BUY")
        self.assertEqual(result["entry_count"], 1)
        self.assertTrue(result["awaiting_signal"])
        self.assertEqual(result["distance_trigger_count"], 1)

    def test_directional_limit_stays_at_three(self):
        result = replay_add_entry_gate([
            {"timestamp": 1, "price": 93000, "signal_side": "BUY"},
            {"timestamp": 2, "price": 80000, "signal_side": "BUY"},
            {"timestamp": 3, "price": 70000, "signal_side": "BUY"},
        ], 100000, "BUY")
        self.assertEqual(result["entry_count"], 3)


if __name__ == "__main__":
    unittest.main()

# Trigger the branch-scoped CI after correcting the replay fixture.
