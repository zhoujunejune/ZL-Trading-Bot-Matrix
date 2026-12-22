import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from signal_audit import SignalAudit


class SignalAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "audit.sqlite3"
        self.audit = SignalAudit(self.db)
        self.start = 1_800_000_000_000

    def tearDown(self):
        self.temp.cleanup()

    def _record(self, now_ms, price, sides=None, raw=None, decisions=None):
        return self.audit.record_scan(
            symbol="BTCUSDC",
            strategy_version="V4.2_TEST",
            now_ms=now_ms,
            candle_15m_open_ms=1_799_999_100_000,
            candle_5m_open_ms=1_799_999_700_000,
            price=price,
            side_diagnostics=sides or {
                "BUY": {"status": "WAIT", "reason": "no long setup"},
                "SELL": {"status": "WAIT", "reason": "no short setup"},
            },
            raw_candidates_by_side=raw,
            execution_decisions=decisions,
        )

    def _rows(self):
        with sqlite3.connect(self.db) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(
                "SELECT * FROM signal_events ORDER BY side"
            ).fetchall()

    def test_records_both_directions_and_keeps_raw_filtered_candidate(self):
        sides = {
            "BUY": {"status": "SIGNAL", "isCountertrend": True,
                    "dominantTrend": "SELL", "entryChannel": "COUNTERTREND_REVERSAL",
                    "setup15": "15M_SWEEP_RECLAIM_REVERSAL", "trigger5": "5M_MICRO_BREAKOUT",
                    "entryQualityScore": 73, "reason": "valid reversal",
                    "signal": {"side": "BUY", "price": 100.5}},
            "SELL": {"status": "STALE", "isCountertrend": False,
                     "reason": "signal expired", "signal": None},
        }
        raw = {"SELL": {"side": "SELL", "price": 99.5, "setup": "stale short"}}
        decisions = {"BUY": {"status": "BLOCKED_GLOBAL", "reason": "live switch off"}}
        result = self._record(self.start, 100, sides, raw, decisions)
        self.assertEqual(result["inserted"], 2)
        rows = self._rows()
        self.assertEqual({row["side"] for row in rows}, {"BUY", "SELL"})
        buy = next(row for row in rows if row["side"] == "BUY")
        sell = next(row for row in rows if row["side"] == "SELL")
        self.assertEqual(buy["status"], "SIGNAL")
        self.assertEqual(buy["is_countertrend"], 1)
        self.assertEqual(buy["entry_channel"], "COUNTERTREND_REVERSAL")
        self.assertEqual(json.loads(buy["snapshot_json"])["executionDecision"]["reason"],
                         "live switch off")
        self.assertEqual(json.loads(sell["snapshot_json"])["rawCandidate"]["setup"],
                         "stale short")

        duplicate = self._record(self.start + 20_000, 101, sides, raw, decisions)
        self.assertEqual(duplicate["inserted"], 0)
        self.assertEqual(len(self._rows()), 2)

    def test_records_directional_price_outcomes_and_excursions(self):
        self._record(self.start, 100)
        self._record(self.start + 61_000, 102)
        rows = self._rows()
        buy = next(row for row in rows if row["side"] == "BUY")
        sell = next(row for row in rows if row["side"] == "SELL")
        buy_checkpoints = json.loads(buy["checkpoints_json"])
        sell_checkpoints = json.loads(sell["checkpoints_json"])
        self.assertEqual(buy_checkpoints["1m"]["status"], "SAMPLED")
        self.assertAlmostEqual(buy_checkpoints["1m"]["directionalChangePct"], 2.0, places=4)
        self.assertAlmostEqual(buy_checkpoints["1m"]["maxFavorableExcursionPct"], 2.0, places=4)
        self.assertAlmostEqual(sell_checkpoints["1m"]["directionalChangePct"], -2.0, places=4)
        self.assertAlmostEqual(sell_checkpoints["1m"]["maxAdverseExcursionPct"], 2.0, places=4)

        self._record(self.start + 301_000, 98)
        rows = self._rows()
        buy = next(row for row in rows if row["side"] == "BUY")
        sell = next(row for row in rows if row["side"] == "SELL")
        buy_checkpoints = json.loads(buy["checkpoints_json"])
        sell_checkpoints = json.loads(sell["checkpoints_json"])
        self.assertAlmostEqual(buy_checkpoints["5m"]["directionalChangePct"], -2.0, places=4)
        self.assertAlmostEqual(buy_checkpoints["5m"]["maxFavorableExcursionPct"], 2.0, places=4)
        self.assertAlmostEqual(buy_checkpoints["5m"]["maxAdverseExcursionPct"], 2.0, places=4)
        self.assertAlmostEqual(sell_checkpoints["5m"]["directionalChangePct"], 2.0, places=4)
        self.assertAlmostEqual(sell_checkpoints["5m"]["maxFavorableExcursionPct"], 2.0, places=4)

    def test_new_five_minute_candle_creates_a_new_observation(self):
        first = self._record(self.start, 100)
        second = self.audit.record_scan(
            symbol="BTCUSDC", strategy_version="V4.2_TEST",
            now_ms=self.start + 300_000,
            candle_15m_open_ms=1_799_999_100_000,
            candle_5m_open_ms=1_800_000_000_000,
            price=101,
            side_diagnostics={"BUY": {"status": "WAIT"}, "SELL": {"status": "WAIT"}},
        )
        self.assertEqual(first["inserted"], 2)
        self.assertEqual(second["inserted"], 2)
        self.assertEqual(len(self._rows()), 4)

    def test_database_is_private_and_integrity_check_passes(self):
        self._record(self.start, 100)
        self.assertEqual(self.db.stat().st_mode & 0o077, 0)
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")


if __name__ == "__main__":
    unittest.main()
