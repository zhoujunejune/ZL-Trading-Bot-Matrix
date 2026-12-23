import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ai_trading_memory import TradingMemory, backup_sqlite_database
from binance_trade_reconciliation import BinanceTradeReconciler
from signal_audit import SignalAudit


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class TradingMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.audit_path = root / "signal-audit.sqlite3"
        self.memory_path = root / "ai-memory.sqlite3"
        self.audit = SignalAudit(self.audit_path)
        self.now = 1_800_000_000_000
        self.reconciler = BinanceTradeReconciler(
            root / "trade-reconciliation.sqlite3", clock=lambda: self.now)

    def tearDown(self):
        self.temp.cleanup()

    def record_signal(self, now_ms, price, candle5, candle15, side="BUY",
                      strategy_version="V4.3_TEST"):
        diagnostic = {
            "status": "SIGNAL",
            "isCountertrend": True,
            "dominantTrend": "SELL",
            "entryChannel": "COUNTERTREND_REVERSAL",
            "setup15": "15M_SWEEP_RECLAIM_REVERSAL",
            "trigger5": "5M_MICRO_BREAKOUT",
            "entryQualityScore": 76,
            "reason": "test signal",
            "signal": {"side": side, "price": price},
        }
        sides = {
            "BUY": diagnostic if side == "BUY" else {"status": "WAIT"},
            "SELL": diagnostic if side == "SELL" else {"status": "WAIT"},
        }
        return self.audit.record_scan(
            symbol="BTCUSDC",
            strategy_version=strategy_version,
            now_ms=now_ms,
            candle_15m_open_ms=candle15,
            candle_5m_open_ms=candle5,
            price=price,
            side_diagnostics=sides,
        )

    def make_memory(self, api_key="", opener=None):
        return TradingMemory(
            db_path=self.memory_path,
            audit_db_path=self.audit_path,
            api_key=api_key,
            clock=lambda: self.now,
            opener=opener,
            trade_reconciler=self.reconciler,
        )

    def test_signal_audit_promotes_wait_to_signal_with_fresh_price_baseline(self):
        candle15 = self.now - 900_000
        candle5 = self.now - 300_000
        self.audit.record_scan(
            symbol="BTCUSDC", strategy_version="V4.3_TEST",
            now_ms=self.now, candle_15m_open_ms=candle15,
            candle_5m_open_ms=candle5, price=100.0,
            side_diagnostics={
                "BUY": {"status":"WAIT","reason":"形态尚未确认"},
                "SELL": {"status":"WAIT","reason":"无信号"},
            },
        )
        candidate = {
            "side":"BUY","price":101.25,"entryChannel":"COUNTERTREND_REVERSAL",
            "dominantTrend":"SELL","isCountertrend":True,
            "setup15":"15M_SWEEP_RECLAIM_REVERSAL",
            "trigger5":"5M_MICRO_BREAKOUT",
        }
        self.audit.record_scan(
            symbol="BTCUSDC", strategy_version="V4.3_TEST",
            now_ms=self.now+5_000, candle_15m_open_ms=candle15,
            candle_5m_open_ms=candle5, price=101.25,
            side_diagnostics={
                "BUY": {"status":"SIGNAL","signal":candidate,
                        "entryChannel":"COUNTERTREND_REVERSAL",
                        "dominantTrend":"SELL","isCountertrend":True,
                        "setup15":"15M_SWEEP_RECLAIM_REVERSAL",
                        "trigger5":"5M_MICRO_BREAKOUT"},
                "SELL": {"status":"WAIT","reason":"无信号"},
            },
        )
        conn = sqlite3.connect(self.audit_path)
        try:
            row = conn.execute("""
                SELECT status,observed_at_ms,signal_price,observation_price,
                       entry_channel,checkpoints_json
                FROM signal_events
                WHERE event_id=?
            """, (SignalAudit._event_id(
                "BTCUSDC","BUY","V4.3_TEST",candle15,candle5),)).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "SIGNAL")
        self.assertEqual(row[1], self.now+5_000)
        self.assertAlmostEqual(row[2], 101.25)
        self.assertAlmostEqual(row[3], 101.25)
        self.assertEqual(row[4], "COUNTERTREND_REVERSAL")
        self.assertEqual(json.loads(row[5]), {})

        # The second database must refresh the promoted event's metadata too,
        # not just its status/checkpoints, otherwise retrieval sees a WAIT row.
        memory = self.make_memory()
        sync_result = memory.sync_signal_cases(self.now+6_000)
        self.assertTrue(sync_result["sourceAvailable"])
        conn = sqlite3.connect(self.memory_path)
        try:
            remembered = conn.execute("""
                SELECT status,observed_at_ms,signal_price,entry_channel
                FROM signal_cases WHERE source_event_id=?
            """, (SignalAudit._event_id(
                "BTCUSDC","BUY","V4.3_TEST",candle15,candle5),)).fetchone()
        finally:
            conn.close()
        self.assertEqual(remembered[0], "SIGNAL")
        self.assertEqual(remembered[1], self.now+5_000)
        self.assertAlmostEqual(remembered[2], 101.25)
        self.assertEqual(remembered[3], "COUNTERTREND_REVERSAL")


    def test_eligible_add_signal_is_a_distinct_memory_case(self):
        candle15 = self.now - 900_000
        candle5 = self.now - 300_000
        new_candidate = {
            "side":"BUY","price":96.0,"entryChannel":"TREND_CONTINUATION",
            "setup15":"15M_PULLBACK_RECLAIM","trigger5":"5M_MICRO_BREAKOUT",
        }
        add_candidate = {
            "side":"BUY","price":95.0,"setup":"INDEPENDENT_ADD_SIGNAL_V2",
            "entry_type":"ADD","setup15":"15M_PULLBACK_RECLAIM",
            "trigger5":"5M_MICRO_BREAKOUT",
        }
        self.audit.record_scan(
            symbol="BTCUSDC", strategy_version="V4.3_TEST",
            now_ms=self.now, candle_15m_open_ms=candle15,
            candle_5m_open_ms=candle5, price=95.0,
            side_diagnostics={
                "BUY":{"status":"SIGNAL","signal":new_candidate,
                       "entryChannel":"TREND_CONTINUATION"},
                "SELL":{"status":"WAIT","reason":"无信号"},
            },
            execution_decisions={
                "BUY":{"status":"ENTRY_ELIGIBLE","entryType":"ADD"},
            },
            add_diagnostics={
                "BUY":{"status":"SIGNAL","signalFresh":True,
                       "signal":add_candidate,
                       "reason":"补仓距离和独立信号均通过"},
            },
        )
        new_event_id = SignalAudit._event_id(
            "BTCUSDC","BUY","V4.3_TEST",candle15,candle5)
        add_event_id = SignalAudit._event_id(
            "BTCUSDC","BUY","V4.3_TEST",candle15,candle5,entry_type="ADD")
        self.assertNotEqual(new_event_id, add_event_id)
        conn = sqlite3.connect(self.audit_path)
        try:
            row = conn.execute("""
                SELECT status,entry_channel,snapshot_json
                FROM signal_events WHERE event_id=?
            """, (add_event_id,)).fetchone()
        finally:
            conn.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "SIGNAL")
        self.assertEqual(row[1], "INDEPENDENT_ADD_SIGNAL_V2")
        self.assertEqual(json.loads(row[2])["entryType"], "ADD")
        conn = sqlite3.connect(self.audit_path)
        try:
            new_row = conn.execute(
                "SELECT status,entry_channel FROM signal_events WHERE event_id=?",
                (new_event_id,),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(new_row, ("SIGNAL", "TREND_CONTINUATION"))
        memory = self.make_memory()
        memory.sync_signal_cases(self.now+1_000)
        conn = sqlite3.connect(self.memory_path)
        try:
            remembered = conn.execute("""
                SELECT status,entry_channel,signal_price
                FROM signal_cases WHERE source_event_id=?
            """, (add_event_id,)).fetchone()
        finally:
            conn.close()
        self.assertEqual(remembered[0], "SIGNAL")
        self.assertEqual(remembered[1], "INDEPENDENT_ADD_SIGNAL_V2")
        self.assertAlmostEqual(remembered[2], 95.0)
        conn = sqlite3.connect(self.memory_path)
        try:
            remembered_new = conn.execute(
                "SELECT status,entry_channel FROM signal_cases WHERE source_event_id=?",
                (new_event_id,),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(remembered_new, ("SIGNAL", "TREND_CONTINUATION"))


    def test_sync_retrieves_similar_cases_and_labels_price_only_metrics(self):
        self.record_signal(self.now, 100.0, self.now, self.now)
        self.record_signal(self.now + 901_000, 102.0,
                           self.now + 300_000, self.now + 900_000)
        memory = self.make_memory()
        result = memory.sync_signal_cases(self.now + 902_000)
        self.assertTrue(result["sourceAvailable"])
        self.assertGreaterEqual(result["synced"], 2)

        cases = memory.retrieve_similar(
            side="BUY",
            entry_channel="COUNTERTREND_REVERSAL",
            dominant_trend="SELL",
            setup15="15M_SWEEP_RECLAIM_REVERSAL",
            trigger5="5M_MICRO_BREAKOUT",
            is_countertrend=True,
        )
        self.assertTrue(cases)
        self.assertEqual(cases[0]["entryChannel"], "COUNTERTREND_REVERSAL")
        self.assertIn("forward15mOutcome", cases[0])
        summary = memory.summary()
        self.assertIn("realizedTradePnlIntegrated", summary)
        self.assertFalse(summary["realizedTradePnlIntegrated"])
        self.assertIn("不等于真实交易盈亏", summary["warning"])

    def test_process_once_uses_historical_cases_and_saves_ai_decision(self):
        self.record_signal(self.now, 100.0, self.now, self.now)
        self.record_signal(self.now + 901_000, 102.0,
                           self.now + 300_000, self.now + 900_000)
        self.record_signal(self.now + 902_000, 101.5,
                           self.now + 600_000, self.now + 900_000)

        self.reconciler.record_signal_link(
            symbol="BTCUSDC",order_id=101,position_side="LONG",
            source_event_id="entry-event-1",strategy_version="V4.3_TEST",
            entry_channel="COUNTERTREND_REVERSAL",entry_type="NEW")
        class ReconciliationAPI:
            def call(self, method, path, params=None, signed=False):
                rows = [
                    {"id":1,"orderId":101,"time":self_outer.now+1,"symbol":"BTCUSDC",
                     "side":"BUY","positionSide":"LONG","qty":"1","price":"100",
                     "realizedPnl":"0","commission":"0.1","commissionAsset":"USDC"},
                    {"id":2,"orderId":102,"time":self_outer.now+2,"symbol":"BTCUSDC",
                     "side":"SELL","positionSide":"LONG","qty":"1","price":"105",
                     "realizedPnl":"5","commission":"0.1","commissionAsset":"USDC"},
                ] if path.endswith("userTrades") else []
                return [x for x in rows if params["startTime"] <= x["time"] <= params["endTime"]]
        self_outer = self
        self.reconciler.sync(ReconciliationAPI(),now_ms=self.now+100)

        captured = {}

        def fake_opener(request, timeout=0):
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "action": "WAIT",
                            "confidence": 0.62,
                            "rationale": "需要更多确认",
                            "risk_flags": ["逆势信号"],
                            "supporting_case_ids": [],
                            "invalidation_conditions": ["跌破结构低点"],
                        }, ensure_ascii=False)
                    }
                }]
            })

        memory = self.make_memory(api_key="test-key", opener=fake_opener)
        result = memory.process_once(
            market_context={"fresh": True, "markPrice": 101.5},
            scan_context={"strategyVersion": "V4.3_TEST"},
            now_ms=self.now + 903_000,
        )
        self.assertEqual(result["analysis"]["status"], "ANALYZED")
        user_prompt = captured["body"]["messages"][1]["content"]
        self.assertIn("similarHistoricalCases", user_prompt)
        self.assertIn("historicalStatistics", user_prompt)
        self.assertIn("realizedTradePerformance", user_prompt)
        self.assertIn("COUNTERTREND_REVERSAL", user_prompt)
        prompt_context = json.loads(user_prompt.split("\n",1)[1])
        self.assertTrue(prompt_context["realizedTradePerformance"]["available"])
        self.assertAlmostEqual(
            prompt_context["realizedTradePerformance"]["closedCycleStatistics"]["netBeforeFundingUSDC"],
            4.8)
        self.assertEqual(captured["body"]["response_format"]["type"], "json_object")
        summary = memory.summary()
        self.assertEqual(summary["aiDecisions"], 1)
        self.assertEqual(summary["latestDecision"]["action"], "WAIT")
        conn = sqlite3.connect(self.memory_path)
        try:
            context = json.loads(conn.execute(
                "SELECT context_json FROM ai_decisions"
            ).fetchone()[0])
            self.assertIn("historicalStatistics", context)
            self.assertIn("similarHistoricalCases", context)
        finally:
            conn.close()

    def test_deepseek_does_not_receive_channel_pnl_when_cycle_rebuild_is_incomplete(self):
        self.record_signal(self.now,100.0,self.now,self.now)
        self.record_signal(self.now+901_000,102.0,self.now+300_000,self.now+900_000)
        self.record_signal(self.now+902_000,101.5,self.now+600_000,self.now+900_000)
        orphan = {
            "id":9,"orderId":109,"time":self.now+10,"symbol":"BTCUSDC",
            "side":"SELL","positionSide":"LONG","qty":"1","price":"90",
            "realizedPnl":"-10","commission":"0.1","commissionAsset":"USDC",
        }
        class ReconciliationAPI:
            def call(self,method,path,params=None,signed=False):
                return [orphan] if path.endswith("userTrades") and params["startTime"]<=orphan["time"]<=params["endTime"] else []
        self.reconciler.sync(ReconciliationAPI(),now_ms=self.now+100)
        captured={}
        def fake_opener(request,timeout=0):
            captured["body"]=json.loads(request.data.decode("utf-8"))
            return FakeResponse({"choices":[{"message":{"content":json.dumps({
                "action":"WAIT","confidence":0.5,"rationale":"test",
                "risk_flags":[],"supporting_case_ids":[],"invalidation_conditions":[]})}}]})
        memory=self.make_memory(api_key="test-key",opener=fake_opener)
        memory.process_once(market_context={"fresh":True,"markPrice":101.5},
                            scan_context={"strategyVersion":"V4.3_TEST"},
                            now_ms=self.now+903_000)
        prompt=captured["body"]["messages"][1]["content"]
        context=json.loads(prompt.split("\n",1)[1])
        performance=context["realizedTradePerformance"]
        self.assertFalse(performance["available"])
        self.assertIsNone(performance["closedCycleStatistics"])
        self.assertFalse(performance["cycleRebuildComplete"])
        self.assertEqual(performance["anomalyCount"],1)

    def test_retrieval_and_summary_do_not_mix_strategy_versions(self):
        self.record_signal(self.now, 100.0, self.now, self.now,
                           strategy_version="V4.2_OLD")
        self.record_signal(self.now + 1_000, 101.0,
                           self.now + 300_000, self.now,
                           strategy_version="V4.3_TEST")
        memory = self.make_memory()
        memory.sync_signal_cases(self.now + 2_000)
        cases = memory.retrieve_similar(
            side="BUY",
            strategy_version="V4.3_TEST",
            entry_channel="COUNTERTREND_REVERSAL",
        )
        self.assertTrue(cases)
        summary = memory.summary(strategy_version="V4.3_TEST")
        self.assertEqual(summary["strategyVersion"], "V4.3_TEST")
        self.assertEqual(summary["signalCases"], 2)

    def test_missing_api_key_never_attempts_remote_call(self):
        self.record_signal(self.now, 100.0, self.now, self.now)
        memory = self.make_memory(api_key="")
        result = memory.process_once(
            market_context={"fresh": True, "markPrice": 100.0},
            now_ms=self.now + 1_000,
        )
        self.assertEqual(result["analysis"], "SKIPPED")
        self.assertEqual(memory.summary()["aiDecisions"], 0)

    def test_decision_validation_is_forward_price_not_pnl(self):
        self.record_signal(self.now, 100.0, self.now, self.now)
        self.record_signal(self.now + 901_000, 102.0,
                           self.now + 300_000, self.now + 900_000)

        def fake_opener(request, timeout=0):
            return FakeResponse({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "action": "BUY",
                            "confidence": 0.7,
                            "rationale": "test",
                            "risk_flags": [],
                            "supporting_case_ids": [],
                            "invalidation_conditions": [],
                        })
                    }
                }]
            })

        memory = self.make_memory(api_key="test-key", opener=fake_opener)
        memory.process_once(
            market_context={"fresh": True, "markPrice": 102.0},
            now_ms=self.now + 902_000,
        )
        updated = memory.validate_decisions(103.0, self.now + 902_000 + 901_000)
        self.assertGreaterEqual(updated, 1)
        conn = sqlite3.connect(self.memory_path)
        try:
            row = conn.execute(
                "SELECT validation_15m_json FROM ai_decisions"
            ).fetchone()
            validation = json.loads(row[0])
            self.assertAlmostEqual(validation["aiActionDirectionalChangePct"], 0.980392, places=5)
            self.assertIn("not trade PnL", validation["metricDefinition"])
            evaluation = memory.summary()["validationByHorizon"]["15m"]
            self.assertEqual(evaluation["candidateSignal"]["sampledCount"], 1)
            self.assertEqual(evaluation["aiActionableDecision"]["sampledCount"], 1)
            self.assertEqual(evaluation["aiActionableDecision"]["positiveCount"], 1)
            self.assertFalse(evaluation["realizedTradePnlIntegrated"])
            self.assertEqual(
                evaluation["metricDefinition"],
                "forward mark-price movement only; not realized trade PnL")
        finally:
            conn.close()

    def test_memory_database_is_private_and_integrity_is_ok(self):
        memory = self.make_memory()
        memory.sync_signal_cases(self.now)
        self.assertEqual(self.memory_path.stat().st_mode & 0o077, 0)
        conn = sqlite3.connect(self.memory_path)
        try:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            conn.close()


    def test_sqlite_online_backup_is_atomic_private_and_restorable(self):
        source = Path(self.temp.name) / "source.sqlite3"
        backup_dir = Path(self.temp.name) / "backups"
        conn = sqlite3.connect(source)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE records(value TEXT NOT NULL)")
            conn.execute("INSERT INTO records(value) VALUES('persisted-trade-memory')")
            conn.commit()
        finally:
            conn.close()
        result = backup_sqlite_database(
            source, backup_dir=backup_dir, now=1_800_000_000, keep=7)
        self.assertTrue(result["ok"])
        backup = Path(result["path"])
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.stat().st_mode & 0o077, 0)
        self.assertFalse(list(backup_dir.glob("*.tmp")))
        restored = Path(self.temp.name) / "restored.sqlite3"
        with sqlite3.connect(backup) as src, sqlite3.connect(restored) as dst:
            src.backup(dst)
            self.assertEqual(dst.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(
                dst.execute("SELECT value FROM records").fetchone()[0],
                "persisted-trade-memory",
            )

    def test_sqlite_backup_retention_keeps_only_seven_daily_copies(self):
        source = Path(self.temp.name) / "retention.sqlite3"
        backup_dir = Path(self.temp.name) / "retention-backups"
        with sqlite3.connect(source) as conn:
            conn.execute("CREATE TABLE records(value INTEGER)")
            conn.execute("INSERT INTO records(value) VALUES(1)")
        for day in range(9):
            result = backup_sqlite_database(
                source, backup_dir=backup_dir,
                now=1_800_000_000 + day * 86_400, keep=7)
            self.assertTrue(result["ok"])
        backups = list(backup_dir.glob("retention-*.sqlite3"))
        self.assertEqual(len(backups), 7)



    def test_api_error_retries_with_bounded_exponential_backoff(self):
        self.record_signal(self.now, 100.0, self.now, self.now)
        attempts = {"count": 0}

        def flaky_opener(request, timeout=0):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("temporary network failure")
            return FakeResponse({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "action": "WAIT",
                            "confidence": 0.4,
                            "rationale": "recovered after transient API error",
                            "risk_flags": [],
                            "supporting_case_ids": [],
                            "invalidation_conditions": [],
                        })
                    }
                }]
            })

        memory = self.make_memory(api_key="test-key", opener=flaky_opener)
        first = memory.process_once(
            market_context={"fresh": True, "markPrice": 100.0},
            scan_context={"strategyVersion": "V4.3_TEST"},
            now_ms=self.now + 1_000,
        )
        self.assertEqual(first["analysis"]["status"], "API_ERROR")
        self.assertEqual(first["analysis"]["retryAtMs"], self.now + 31_000)
        self.assertEqual(attempts["count"], 1)

        deferred = memory.process_once(
            market_context={"fresh": True, "markPrice": 100.1},
            scan_context={"strategyVersion": "V4.3_TEST"},
            now_ms=self.now + 20_000,
        )
        self.assertEqual(deferred["analysis"], "NO_NEW_SIGNAL")
        self.assertEqual(attempts["count"], 1)

        recovered = memory.process_once(
            market_context={"fresh": True, "markPrice": 100.2},
            scan_context={"strategyVersion": "V4.3_TEST"},
            now_ms=self.now + 31_001,
        )
        self.assertEqual(recovered["analysis"]["status"], "ANALYZED")
        self.assertEqual(attempts["count"], 2)
        conn = sqlite3.connect(self.memory_path)
        try:
            row = conn.execute(
                "SELECT status,retry_count,next_retry_at_ms FROM ai_decisions"
            ).fetchone()
            self.assertEqual(row[0], "ANALYZED")
            self.assertEqual(row[1], 1)
            self.assertIsNone(row[2])
        finally:
            conn.close()



    def test_stale_pending_decision_is_recovered_after_worker_restart(self):
        self.record_signal(self.now, 100.0, self.now, self.now)

        def successful_opener(request, timeout=0):
            return FakeResponse({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "action": "WAIT",
                            "confidence": 0.3,
                            "rationale": "recovered abandoned pending analysis",
                            "risk_flags": [],
                            "supporting_case_ids": [],
                            "invalidation_conditions": [],
                        })
                    }
                }]
            })

        memory = self.make_memory(api_key="test-key", opener=successful_opener)
        memory.sync_signal_cases(self.now + 1_000)
        conn = sqlite3.connect(self.memory_path)
        try:
            event_id = conn.execute(
                "SELECT source_event_id FROM signal_cases WHERE status='SIGNAL'"
            ).fetchone()[0]
            conn.execute("""
                INSERT INTO ai_decisions (
                    decision_id,source_event_id,created_at_ms,model,prompt_version,
                    candidate_side,observed_price,status
                ) VALUES(?,?,?,?,?,?,?,'PENDING')
            """, ("abandoned-pending",event_id,self.now-120_000,
                  "test-model","test-prompt","BUY",100.0))
            conn.commit()
        finally:
            conn.close()

        recovered = memory.process_once(
            market_context={"fresh": True, "markPrice": 100.2},
            scan_context={"strategyVersion": "V4.3_TEST"},
            now_ms=self.now + 2_000,
        )
        self.assertEqual(recovered["analysis"]["status"], "ANALYZED")
        conn = sqlite3.connect(self.memory_path)
        try:
            row = conn.execute(
                "SELECT status,retry_count FROM ai_decisions WHERE source_event_id=?",
                (event_id,),
            ).fetchone()
            self.assertEqual(row, ("ANALYZED", 1))
        finally:
            conn.close()


    def test_deepseek_json_prompt_includes_explicit_object_example(self):
        captured = {}
        expected = {
            "action": "WAIT", "confidence": 0.5, "rationale": "test",
            "risk_flags": [], "supporting_case_ids": [],
            "invalidation_conditions": [],
        }
        def opener(request, timeout=0):
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse({"choices": [{
                "finish_reason": "stop",
                "message": {"content": json.dumps(expected, ensure_ascii=False)}
            }]})
        memory = self.make_memory(api_key="test-key", opener=opener)
        result = memory._call_deepseek({"candidate": {"side": "BUY"}})
        self.assertEqual(result["action"], "WAIT")
        self.assertIn('"action":"WAIT"', captured["body"]["messages"][0]["content"])
        self.assertEqual(captured["body"]["response_format"], {"type": "json_object"})
        self.assertEqual(captured["body"]["max_tokens"], 2400)

    def test_deepseek_parser_accepts_fenced_json_compatibly(self):
        payload = {
            "action": "SELL", "confidence": 0.7, "rationale": "结构转弱",
            "risk_flags": [], "supporting_case_ids": [],
            "invalidation_conditions": [],
        }
        def opener(request, timeout=0):
            fence = chr(96) * 3
            return FakeResponse({"choices": [{
                "finish_reason": "stop",
                "message": {"content": fence + "json\n" + json.dumps(payload, ensure_ascii=False) + "\n" + fence}
            }]})
        memory = self.make_memory(api_key="test-key", opener=opener)
        result = memory._call_deepseek({"candidate": {"side": "SELL"}})
        self.assertEqual(result["action"], "SELL")
        self.assertEqual(result["confidence"], 0.7)

    def test_deepseek_truncated_output_is_classified_separately(self):
        def opener(request, timeout=0):
            return FakeResponse({"choices": [{
                "finish_reason": "length",
                "message": {"content": '{"action":"WAIT"'}
            }]})
        memory = self.make_memory(api_key="test-key", opener=opener)
        with self.assertRaisesRegex(RuntimeError, "DEEPSEEK_OUTPUT_TRUNCATED"):
            memory._call_deepseek({"candidate": {"side": "BUY"}})


if __name__ == "__main__":
    unittest.main()
