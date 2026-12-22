import tempfile
import unittest
from pathlib import Path

from binance_trade_reconciliation import BinanceTradeReconciler


class FakeAPI:
    def __init__(self, fills=None, income=None):
        self.fills = fills or []
        self.income = income or []
        self.calls = []

    def call(self, method, path, params=None, signed=False):
        self.calls.append((method, path, dict(params or {}), signed))
        rows = self.fills if path.endswith("userTrades") else self.income
        start, end = params["startTime"], params["endTime"]
        return [x for x in rows if start <= x["time"] <= end]


class BinanceTradeReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "reconciliation.sqlite3"
        self.recon = BinanceTradeReconciler(self.db, clock=lambda: 1_800_000_000_000)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def fill(tid, time_ms, side, position_side, qty, price, pnl=0, fee=0.01):
        return {
            "id": tid, "orderId": tid + 100, "time": time_ms,
            "symbol": "BTCUSDC", "side": side, "positionSide": position_side,
            "qty": str(qty), "price": str(price), "realizedPnl": str(pnl),
            "commission": str(fee), "commissionAsset": "USDC",
        }

    def test_rebuilds_hedge_long_and_short_independently(self):
        rows = [
            self.fill(1, 1000, "BUY", "LONG", 1, 100, fee=0.1),
            self.fill(2, 1100, "SELL", "SHORT", 2, 110, fee=0.2),
            self.fill(3, 1200, "SELL", "LONG", 1, 102, pnl=2, fee=0.1),
            self.fill(4, 1300, "BUY", "SHORT", 2, 105, pnl=10, fee=0.2),
        ]
        cycles, anomalies = self.recon.rebuild_cycles(rows)
        self.assertFalse(anomalies)
        self.assertEqual(len(cycles), 2)
        by_side = {x["positionSide"]: x for x in cycles}
        self.assertAlmostEqual(by_side["LONG"]["averageEntryPrice"], 100)
        self.assertAlmostEqual(by_side["LONG"]["netBeforeFunding"], 1.8)
        self.assertAlmostEqual(by_side["SHORT"]["netBeforeFunding"], 9.6)
        self.assertTrue(all(x["closed"] for x in cycles))

    def test_adds_and_partial_closes_stay_in_one_position_cycle(self):
        rows = [
            self.fill(1, 1000, "BUY", "LONG", 1, 100, fee=0.1),
            self.fill(2, 1100, "BUY", "LONG", 1, 120, fee=0.1),
            self.fill(3, 1200, "SELL", "LONG", 0.5, 130, pnl=10, fee=0.05),
            self.fill(4, 1300, "SELL", "LONG", 1.5, 110, pnl=0, fee=0.15),
        ]
        cycles, anomalies = self.recon.rebuild_cycles(rows)
        self.assertFalse(anomalies)
        self.assertEqual(len(cycles), 1)
        cycle = cycles[0]
        self.assertTrue(cycle["closed"])
        self.assertAlmostEqual(cycle["averageEntryPrice"], 110)
        self.assertAlmostEqual(cycle["realizedPnl"], 10)
        self.assertAlmostEqual(cycle["commission"], 0.4)
        self.assertAlmostEqual(cycle["netBeforeFunding"], 9.6)

    def test_read_only_sync_deduplicates_and_keeps_funding_unallocated(self):
        fills = [
            self.fill(1, 1_799_999_900_000, "BUY", "LONG", 1, 100, fee=0.1),
            self.fill(2, 1_799_999_950_000, "SELL", "LONG", 1, 110, pnl=10, fee=0.1),
        ]
        funding = [{
            "symbol": "BTCUSDC", "tranId": 55, "time": 1_799_999_925_000,
            "income": "-0.02", "asset": "USDC", "incomeType": "FUNDING_FEE",
        }]
        api = FakeAPI(fills, funding)
        first = self.recon.sync(api)
        self.assertTrue(self.recon.record_signal_link(
            symbol="BTCUSDC",order_id=101,position_side="LONG",
            source_event_id="event-long-1",strategy_version="V4.3_TEST",
            entry_channel="CHANNEL_A",entry_type="NEW"))
        linked_before_resync = self.recon.summary()
        self.assertEqual(linked_before_resync["attributedClosedCycles"], 1)
        self.assertIn("V4.3_TEST::CHANNEL_A", linked_before_resync["byEntryChannel"])
        second = self.recon.sync(api)
        summary = self.recon.summary()
        self.assertTrue(first["ok"] and second["ok"])
        self.assertEqual(summary["fillCount"], 2)
        self.assertEqual(summary["fundingRecordCount"], 1)
        self.assertAlmostEqual(summary["realizedPnlUSDC"], 10)
        self.assertAlmostEqual(summary["commissionUSDC"], 0.2)
        self.assertAlmostEqual(summary["fundingUSDC"], -0.02)
        self.assertEqual(summary["fundingAllocation"], "UNALLOCATED_BY_POSITION_SIDE")
        self.assertTrue(summary["realizedTradePnlIntegrated"])
        self.assertEqual(summary["attributedClosedCycles"],1)
        self.assertEqual(summary["byEntryChannel"]["V4.3_TEST::CHANNEL_A"]["closedCycles"],1)
        self.assertAlmostEqual(summary["byEntryChannel"]["V4.3_TEST::CHANNEL_A"]["netBeforeFundingUSDC"],9.8)
        self.assertTrue(all(call[0] == "GET" and call[3] for call in api.calls))
        self.assertFalse(any("/order" in call[1] for call in api.calls))

    def test_realized_channel_statistics_never_mix_strategy_versions(self):
        base = 1_799_999_900_000
        fills = [
            self.fill(1, base, "BUY", "LONG", 1, 100, fee=0.1),
            self.fill(2, base+100, "SELL", "LONG", 1, 102, pnl=2, fee=0.1),
            self.fill(3, base+200, "BUY", "LONG", 1, 100, fee=0.1),
            self.fill(4, base+300, "SELL", "LONG", 1, 98, pnl=-2, fee=0.1),
        ]
        links = [
            {"symbol":"BTCUSDC","order_id":101,"position_side":"LONG",
             "source_event_id":"old-event","strategy_version":"V4.2",
             "entry_channel":"CHANNEL_X","entry_type":"NEW"},
            {"symbol":"BTCUSDC","order_id":103,"position_side":"LONG",
             "source_event_id":"new-event","strategy_version":"V4.3",
             "entry_channel":"CHANNEL_X","entry_type":"NEW"},
        ]
        for link in links:
            self.recon.record_signal_link(**link)
        api = FakeAPI(fills, [])
        self.recon.sync(api)
        summary = self.recon.summary()
        self.assertIn("V4.2::CHANNEL_X", summary["byEntryChannel"])
        self.assertIn("V4.3::CHANNEL_X", summary["byEntryChannel"])
        self.assertAlmostEqual(
            summary["byEntryChannel"]["V4.2::CHANNEL_X"]["netBeforeFundingUSDC"], 1.8)
        self.assertAlmostEqual(
            summary["byEntryChannel"]["V4.3::CHANNEL_X"]["netBeforeFundingUSDC"], -2.2)

    def test_unconverted_commission_prevents_false_net_pnl(self):
        base = 1_799_999_900_000
        entry = self.fill(1,base,"BUY","LONG",1,100,fee=0.01)
        entry["commissionAsset"] = "BNB"
        exit_fill = self.fill(2,base+100,"SELL","LONG",1,102,pnl=2,fee=0.1)
        api = FakeAPI([entry,exit_fill],[])
        self.recon.sync(api)
        summary = self.recon.summary()
        self.assertFalse(summary["netAccountingComplete"])
        self.assertIsNone(summary["netBeforeFundingUSDC"])
        self.assertEqual(summary["cyclesWithUnconvertedCommission"],1)

    def test_missing_commission_asset_is_unknown_not_assumed_usdc(self):
        base = 1_799_999_900_000
        entry = self.fill(1,base,"BUY","LONG",1,100,fee=0.01)
        entry.pop("commissionAsset")
        exit_fill = self.fill(2,base+100,"SELL","LONG",1,102,pnl=2,fee=0.1)
        self.recon.sync(FakeAPI([entry,exit_fill],[]))
        summary = self.recon.summary()
        self.assertFalse(summary["netAccountingComplete"])
        self.assertIsNone(summary["netBeforeFundingUSDC"])
        self.assertEqual(summary["cyclesWithUnconvertedCommission"],1)

    def test_malformed_exchange_fill_aborts_sync_without_advancing_cursor(self):
        base=1_799_999_900_000
        malformed=self.fill(1,base,"BUY","LONG",1,100)
        malformed.pop("realizedPnl")
        with self.assertRaisesRegex(RuntimeError,"BINANCE_FILL_ROW_MISSING_REQUIRED_FIELDS"):
            self.recon.sync(FakeAPI([malformed],[]),now_ms=base+100)
        summary=self.recon.summary()
        self.assertEqual(summary["fillCount"],0)
        self.assertIsNone(summary["lastSyncAtMs"])

    def test_orphan_reduction_makes_accounting_incomplete(self):
        base = 1_799_999_900_000
        orphan = self.fill(9,base,"SELL","LONG",1,90,pnl=-10)
        self.recon.sync(FakeAPI([orphan],[]))
        summary = self.recon.summary()
        self.assertFalse(summary["cycleRebuildComplete"])
        self.assertFalse(summary["realizedPnlComplete"])
        self.assertIsNone(summary["netBeforeFundingUSDC"])
        self.assertEqual(summary["anomalyCount"],1)

    def test_initial_sync_is_bounded_to_90_days_and_seven_day_windows(self):
        now = 1_800_000_000_000
        api = FakeAPI([],[])
        result = self.recon.sync(api,now_ms=now)
        self.assertEqual(result["coverageStartMs"],now-90*86_400_000)
        self.assertTrue(api.calls)
        for method,path,params,signed in api.calls:
            self.assertEqual(method,"GET")
            self.assertTrue(signed)
            self.assertLessEqual(params["endTime"]-params["startTime"]+1,7*86_400_000)

    def test_reconciliation_database_survives_worker_restart(self):
        base = 1_799_999_900_000
        fills = [
            self.fill(1,base,"BUY","LONG",1,100,fee=0.1),
            self.fill(2,base+100,"SELL","LONG",1,102,pnl=2,fee=0.1),
        ]
        self.recon.record_signal_link(
            symbol="BTCUSDC",order_id=101,position_side="LONG",
            source_event_id="restart-event",strategy_version="V4.3",
            entry_channel="CHANNEL_RESTART",entry_type="NEW")
        self.recon.sync(FakeAPI(fills,[]))
        reopened = BinanceTradeReconciler(self.db,clock=lambda:1_800_000_000_000)
        summary = reopened.summary()
        self.assertEqual(summary["fillCount"],2)
        self.assertEqual(summary["attributedClosedCycles"],1)
        self.assertIn("V4.3::CHANNEL_RESTART",summary["byEntryChannel"])

    def test_schema_migrates_existing_fill_table_with_attribution_columns(self):
        import sqlite3
        legacy_db=Path(self.temp.name)/"legacy.sqlite3"
        conn=sqlite3.connect(legacy_db)
        try:
            conn.execute("""CREATE TABLE fills(
                symbol TEXT NOT NULL,trade_id TEXT NOT NULL,order_id TEXT,
                time_ms INTEGER NOT NULL,side TEXT NOT NULL,position_side TEXT NOT NULL,
                qty REAL NOT NULL,price REAL NOT NULL,realized_pnl REAL NOT NULL,
                commission REAL NOT NULL,commission_asset TEXT,raw_json TEXT NOT NULL,
                PRIMARY KEY(symbol,trade_id))""")
            conn.commit()
        finally:
            conn.close()
        migrated=BinanceTradeReconciler(legacy_db)
        conn=sqlite3.connect(legacy_db)
        try:
            columns={x[1] for x in conn.execute("PRAGMA table_info(fills)")}
        finally:
            conn.close()
        self.assertTrue({"source_event_id","strategy_version","entry_channel","entry_type"}.issubset(columns))
        self.assertTrue(migrated.summary()["ok"])

    def test_orphan_reduce_is_reported_not_silently_attributed(self):
        rows = [self.fill(9, 1000, "SELL", "LONG", 1, 90, pnl=-10)]
        cycles, anomalies = self.recon.rebuild_cycles(rows)
        self.assertFalse(cycles)
        self.assertEqual(anomalies[0]["reason"], "ORPHAN_REDUCE_FILL")


    def test_malformed_numeric_fill_values_abort_sync_instead_of_becoming_zero(self):
        base = 1_799_999_900_000
        cases = [
            ("qty", "not-a-number", "BINANCE_FILL_NUMERIC_FIELD_INVALID:qty"),
            ("price", "NaN", "BINANCE_FILL_NUMERIC_FIELD_INVALID:price"),
            ("realizedPnl", "bad-pnl", "BINANCE_FILL_NUMERIC_FIELD_INVALID:realizedPnl"),
            ("commission", "bad-fee", "BINANCE_FILL_NUMERIC_FIELD_INVALID:commission"),
            ("commission", "-0.1", "BINANCE_FILL_NUMERIC_FIELD_OUT_OF_RANGE:commission"),
        ]
        for field, value, error in cases:
            with self.subTest(field=field, value=value):
                temp_db = Path(self.temp.name) / (field + str(len(value)) + ".sqlite3")
                recon = BinanceTradeReconciler(temp_db, clock=lambda: base + 100)
                malformed = self.fill(1, base, "BUY", "LONG", 1, 100)
                malformed[field] = value
                with self.assertRaisesRegex(RuntimeError, error):
                    recon.sync(FakeAPI([malformed], []), now_ms=base + 100)
                summary = recon.summary()
                self.assertEqual(summary["fillCount"], 0)
                self.assertIsNone(summary["lastSyncAtMs"])

    def test_malformed_funding_amount_rolls_back_fill_sync_and_cursor(self):
        base = 1_799_999_900_000
        fill = self.fill(1, base, "BUY", "LONG", 1, 100)
        bad_funding = {
            "symbol": "BTCUSDC", "tranId": 77, "time": base,
            "income": "invalid-income", "asset": "USDC", "incomeType": "FUNDING_FEE",
        }
        with self.assertRaisesRegex(RuntimeError, "BINANCE_FILL_NUMERIC_FIELD_INVALID:funding.income"):
            self.recon.sync(FakeAPI([fill], [bad_funding]), now_ms=base + 100)
        summary = self.recon.summary()
        self.assertEqual(summary["fillCount"], 0)
        self.assertEqual(summary["fundingRecordCount"], 0)
        self.assertIsNone(summary["lastSyncAtMs"])


if __name__ == "__main__":
    unittest.main()
