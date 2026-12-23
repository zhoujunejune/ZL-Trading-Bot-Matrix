"""Persistent retrieval memory and shadow analysis for BTCUSDC futures.

This module is research-only. It never imports the order engine and never submits,
modifies, or cancels Binance orders. Signal-audit outcomes are forward price
observations, not realized trade PnL.
"""
import json
import math
import os
import pathlib
import sqlite3
import time
import urllib.error
import urllib.request
import uuid

from binance_trade_reconciliation import BinanceTradeReconciler

DEFAULT_MEMORY_DB = "/var/lib/zl-futures-bot/ai-trading-memory.sqlite3"
DEFAULT_AUDIT_DB = "/var/lib/zl-futures-bot/signal-audit.sqlite3"
DEFAULT_MODEL = "deepseek-flash"
PROMPT_VERSION = "haipai-memory-v1"
HORIZONS = (("15m", 900_000), ("60m", 3_600_000))
API_RETRY_BASE_MS = 30_000
API_RETRY_MAX_MS = 240_000
MAX_API_RETRIES = 4
PENDING_STALE_MS = 60_000


def backup_sqlite_database(source_path, backup_dir=None, now=None, keep=7):
    """Create an atomic, integrity-checked local SQLite backup using the online API."""
    source = pathlib.Path(source_path)
    if not source.is_file():
        return {"ok": False, "reason": "SOURCE_NOT_FOUND"}
    destination_dir = pathlib.Path(
        backup_dir or os.getenv("AI_MEMORY_BACKUP_DIR")
        or "/var/lib/zl-futures-bot/backups"
    )
    destination_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(destination_dir, 0o700)
    except OSError:
        pass
    stamp = time.strftime("%Y%m%d", time.gmtime(
        (time.time() if now is None else float(now))
    ))
    target = destination_dir / (source.stem + "-" + stamp + source.suffix)
    temporary = target.with_name(target.name + ".tmp")
    try:
        source_uri = "file:" + str(source.resolve()) + "?mode=ro"
        src = sqlite3.connect(source_uri, uri=True, timeout=10)
        dst = sqlite3.connect(str(temporary), timeout=10)
        try:
            src.backup(dst)
            check = dst.execute("PRAGMA integrity_check").fetchone()
            if not check or check[0] != "ok":
                raise RuntimeError("SQLITE_BACKUP_INTEGRITY_CHECK_FAILED")
        finally:
            dst.close()
            src.close()
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        os.replace(temporary, target)
        try:
            dir_fd = os.open(str(destination_dir), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
        backups = sorted(
            destination_dir.glob(source.stem + "-*" + source.suffix),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for stale in backups[max(1, int(keep)):]:
            try:
                stale.unlink()
            except OSError:
                pass
        return {"ok": True, "path": str(target), "integrity": "ok"}
    finally:
        try:
            if temporary.exists():
                temporary.unlink()
        except OSError:
            pass


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


class TradingMemory:
    """Durable external memory; DeepSeek receives retrieved evidence per request."""

    def __init__(self, db_path=None, audit_db_path=None, api_key=None,
                 model=None, clock=None, opener=None, trade_reconciler=None):
        self.db_path = pathlib.Path(db_path or os.getenv("AI_MEMORY_DB_PATH")
                                    or DEFAULT_MEMORY_DB)
        self.audit_db_path = pathlib.Path(
            audit_db_path or os.getenv("SIGNAL_AUDIT_DB_PATH") or DEFAULT_AUDIT_DB)
        self.api_key = api_key if api_key is not None else os.getenv("DEEPSEEK_API_KEY", "")
        self.model = model or os.getenv("DEEPSEEK_MODEL", DEFAULT_MODEL)
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.opener = opener or urllib.request.urlopen
        self.trade_reconciler = trade_reconciler
        self._ensure_schema()

    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        return conn

    def _ensure_schema(self):
        conn = self._connect()
        try:
            with conn:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS signal_cases (
                        source_event_id TEXT PRIMARY KEY,
                        symbol TEXT NOT NULL,
                        side TEXT NOT NULL,
                        strategy_version TEXT NOT NULL,
                        observed_at_ms INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        is_countertrend INTEGER NOT NULL,
                        dominant_trend TEXT,
                        entry_channel TEXT,
                        setup15 TEXT,
                        trigger5 TEXT,
                        quality_score REAL,
                        signal_price REAL,
                        checkpoints_json TEXT NOT NULL DEFAULT '{}',
                        snapshot_json TEXT NOT NULL DEFAULT '{}',
                        synced_at_ms INTEGER NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_ai_cases_lookup
                    ON signal_cases(side, entry_channel, observed_at_ms DESC);
                    CREATE TABLE IF NOT EXISTS ai_decisions (
                        decision_id TEXT PRIMARY KEY,
                        source_event_id TEXT NOT NULL UNIQUE,
                        created_at_ms INTEGER NOT NULL,
                        model TEXT NOT NULL,
                        prompt_version TEXT NOT NULL,
                        candidate_side TEXT NOT NULL,
                        observed_price REAL,
                        action TEXT,
                        confidence REAL,
                        rationale TEXT,
                        context_json TEXT NOT NULL DEFAULT '{}',
                        risk_flags_json TEXT NOT NULL DEFAULT '[]',
                        evidence_json TEXT NOT NULL DEFAULT '[]',
                        response_json TEXT NOT NULL DEFAULT '{}',
                        status TEXT NOT NULL,
                        error_code TEXT,
                        validation_15m_json TEXT,
                        validation_60m_json TEXT,
                        retry_count INTEGER NOT NULL DEFAULT 0,
                        next_retry_at_ms INTEGER,
                        FOREIGN KEY(source_event_id) REFERENCES signal_cases(source_event_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_ai_decisions_validation
                    ON ai_decisions(status, created_at_ms);
                    CREATE TABLE IF NOT EXISTS memory_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                """)
                decision_columns = {
                    row["name"] for row in conn.execute("PRAGMA table_info(ai_decisions)")
                }
                if "context_json" not in decision_columns:
                    conn.execute(
                        "ALTER TABLE ai_decisions ADD COLUMN context_json TEXT NOT NULL DEFAULT '{}'"
                    )
                if "retry_count" not in decision_columns:
                    conn.execute(
                        "ALTER TABLE ai_decisions ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0"
                    )
                if "next_retry_at_ms" not in decision_columns:
                    conn.execute(
                        "ALTER TABLE ai_decisions ADD COLUMN next_retry_at_ms INTEGER"
                    )
        finally:
            conn.close()

    def sync_signal_cases(self, now_ms=None):
        """Copy research observations from the audit DB; never alter its source rows."""
        now_ms = int(self.clock() if now_ms is None else now_ms)
        if not self.audit_db_path.is_file():
            return {"synced": 0, "sourceAvailable": False}
        uri = "file:" + str(self.audit_db_path) + "?mode=ro"
        source = sqlite3.connect(uri, uri=True, timeout=5.0)
        source.row_factory = sqlite3.Row
        target = self._connect()
        synced = 0
        try:
            # Backfill the recent 30 days on first run. Thereafter refresh recent
            # two-hour outcomes plus newly appended rows. No full-table scan per loop.
            with target:
                meta = target.execute(
                    "SELECT value FROM memory_meta WHERE key='initial_backfill_done'"
                ).fetchone()
                if not meta:
                    rows = source.execute("""
                        SELECT event_id,symbol,side,strategy_version,observed_at_ms,status,
                               is_countertrend,dominant_trend,entry_channel,setup15,trigger5,
                               quality_score,signal_price,checkpoints_json,snapshot_json
                        FROM signal_events
                        WHERE observed_at_ms >= ?
                        ORDER BY observed_at_ms DESC LIMIT 50000
                    """, (now_ms - 30 * 86_400_000,)).fetchall()
                else:
                    rows = source.execute("""
                        SELECT event_id,symbol,side,strategy_version,observed_at_ms,status,
                               is_countertrend,dominant_trend,entry_channel,setup15,trigger5,
                               quality_score,signal_price,checkpoints_json,snapshot_json
                        FROM signal_events
                        WHERE observed_at_ms >= ?
                        ORDER BY observed_at_ms DESC LIMIT 10000
                    """, (now_ms - 2 * 3_600_000,)).fetchall()
                for row in rows:
                    target.execute("""
                        INSERT INTO signal_cases (
                            source_event_id,symbol,side,strategy_version,observed_at_ms,status,
                            is_countertrend,dominant_trend,entry_channel,setup15,trigger5,
                            quality_score,signal_price,checkpoints_json,snapshot_json,synced_at_ms
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(source_event_id) DO UPDATE SET
                            observed_at_ms=excluded.observed_at_ms,
                            status=excluded.status,
                            is_countertrend=excluded.is_countertrend,
                            dominant_trend=excluded.dominant_trend,
                            entry_channel=excluded.entry_channel,
                            setup15=excluded.setup15,
                            trigger5=excluded.trigger5,
                            quality_score=excluded.quality_score,
                            signal_price=excluded.signal_price,
                            checkpoints_json=excluded.checkpoints_json,
                            snapshot_json=excluded.snapshot_json,
                            synced_at_ms=excluded.synced_at_ms
                    """, (
                        row["event_id"], row["symbol"], row["side"], row["strategy_version"],
                        row["observed_at_ms"], row["status"], row["is_countertrend"],
                        row["dominant_trend"], row["entry_channel"], row["setup15"],
                        row["trigger5"], row["quality_score"], row["signal_price"],
                        row["checkpoints_json"] or "{}", row["snapshot_json"] or "{}",
                        now_ms,
                    ))
                    synced += 1
                target.execute("""
                    INSERT INTO memory_meta(key,value) VALUES('initial_backfill_done','1')
                    ON CONFLICT(key) DO UPDATE SET value='1'
                """)
            return {"synced": synced, "sourceAvailable": True}
        finally:
            source.close()
            target.close()

    @staticmethod
    def _case_outcome(row, horizon="15m"):
        try:
            checkpoints = json.loads(row["checkpoints_json"] or "{}")
            point = checkpoints.get(horizon) or {}
            if point.get("status") != "SAMPLED":
                return None
            return {
                "status": "SAMPLED",
                "directionalChangePct": _number(point.get("directionalChangePct")),
                "maxFavorableExcursionPct": _number(point.get("maxFavorableExcursionPct")),
                "maxAdverseExcursionPct": _number(point.get("maxAdverseExcursionPct")),
                "sampleLagMs": point.get("sampleLagMs"),
            }
        except (TypeError, ValueError):
            return None

    def _stats(self, conn, side=None, channel=None, strategy_version=None):
        clauses = ["status='SIGNAL'"]
        args = []
        if strategy_version:
            clauses.append("strategy_version=?")
            args.append(strategy_version)
        if side:
            clauses.append("side=?")
            args.append(side)
        if channel:
            clauses.append("entry_channel=?")
            args.append(channel)
        rows = conn.execute(
            "SELECT * FROM signal_cases WHERE " + " AND ".join(clauses), args
        ).fetchall()
        sampled = []
        for row in rows:
            outcome = self._case_outcome(row, "15m")
            if outcome and outcome["directionalChangePct"] is not None:
                sampled.append(outcome["directionalChangePct"])
        count = len(sampled)
        wins = sum(1 for value in sampled if value > 0)
        return {
            "signalCount": len(rows),
            "sampled15mCount": count,
            "positive15mCount": wins,
            "negativeOrFlat15mCount": count - wins,
            "positiveRatePct": round(wins / count * 100, 2) if count else None,
            "averageDirectionalChangePct": round(sum(sampled) / count, 5) if count else None,
            "sampleQuality": "LOW" if count < 30 else "OBSERVATIONAL",
            "metricDefinition": "15m forward directional price change; not realized trade PnL",
        }

    def _decision_validation_stats(self, conn, strategy_version=None, horizon="15m"):
        """Aggregate forward-price validation separately from realized trade PnL."""
        if horizon not in ("15m", "60m"):
            raise ValueError("UNSUPPORTED_VALIDATION_HORIZON")
        column = "validation_" + horizon + "_json"
        rows = conn.execute("""
            SELECT d.action, d.candidate_side, d."""+column+""" AS validation_json
            FROM ai_decisions d
            JOIN signal_cases c ON c.source_event_id=d.source_event_id
            WHERE d.status='ANALYZED'
              AND (? IS NULL OR c.strategy_version=?)
              AND d."""+column+""" IS NOT NULL
        """, (strategy_version, strategy_version)).fetchall()
        candidate_returns = []
        ai_returns = []
        wait_count = 0
        for row in rows:
            try:
                validation = json.loads(row["validation_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if validation.get("status") != "SAMPLED":
                continue
            candidate = _number(validation.get("candidateDirectionalChangePct"))
            if candidate is not None:
                candidate_returns.append(candidate)
            ai_value = _number(validation.get("aiActionDirectionalChangePct"))
            if ai_value is not None and row["action"] in ("BUY", "SELL"):
                ai_returns.append(ai_value)
            elif row["action"] == "WAIT":
                wait_count += 1

        def metrics(values):
            count = len(values)
            positive = sum(1 for value in values if value > 0)
            return {
                "sampledCount": count,
                "positiveCount": positive,
                "negativeOrFlatCount": count - positive,
                "positiveRatePct": round(positive / count * 100, 2) if count else None,
                "averageDirectionalChangePct": round(sum(values) / count, 6) if count else None,
                "sampleQuality": "LOW" if count < 30 else "OBSERVATIONAL",
            }

        return {
            "horizon": horizon,
            "candidateSignal": metrics(candidate_returns),
            "aiActionableDecision": metrics(ai_returns),
            "waitDecisionCount": wait_count,
            "metricDefinition": "forward mark-price movement only; not realized trade PnL",
            "realizedTradePnlIntegrated": False,
        }

    def summary(self, strategy_version=None):
        conn = self._connect()
        try:
            if not strategy_version:
                latest_version = conn.execute("""
                    SELECT strategy_version FROM signal_cases
                    ORDER BY observed_at_ms DESC LIMIT 1
                """).fetchone()
                strategy_version = latest_version["strategy_version"] if latest_version else None
            version_clause = " WHERE strategy_version=?" if strategy_version else ""
            version_args = (strategy_version,) if strategy_version else ()
            total_cases = conn.execute(
                "SELECT COUNT(*) FROM signal_cases" + version_clause, version_args
            ).fetchone()[0]
            decision_clause = " WHERE source_event_id IN (SELECT source_event_id FROM signal_cases WHERE strategy_version=?)" if strategy_version else ""
            total_decisions = conn.execute(
                "SELECT COUNT(*) FROM ai_decisions" + decision_clause, version_args
            ).fetchone()[0]
            pending = conn.execute(
                "SELECT COUNT(*) FROM ai_decisions" + decision_clause +
                (" AND status='PENDING'" if decision_clause else " WHERE status='PENDING'"),
                version_args,
            ).fetchone()[0]
            latest = conn.execute("""
                SELECT d.created_at_ms,d.candidate_side,d.action,d.confidence,d.status,d.model
                FROM ai_decisions d
                JOIN signal_cases c ON c.source_event_id=d.source_event_id
                WHERE (? IS NULL OR c.strategy_version=?)
                ORDER BY d.created_at_ms DESC LIMIT 1
            """, (strategy_version, strategy_version)).fetchone()
            channels = conn.execute("""
                SELECT DISTINCT entry_channel FROM signal_cases
                WHERE status='SIGNAL' AND entry_channel IS NOT NULL
                  AND (? IS NULL OR strategy_version=?)
                ORDER BY entry_channel
            """, (strategy_version, strategy_version)).fetchall()
            by_channel = {}
            for row in channels:
                channel = row["entry_channel"]
                by_channel[channel] = {
                    side: self._stats(conn, side=side, channel=channel,
                                      strategy_version=strategy_version)
                    for side in ("BUY", "SELL")
                }
            return {
                "ok": True,
                "memoryDbAvailable": True,
                "apiConfigured": bool(self.api_key),
                "model": self.model,
                "strategyVersion": strategy_version,
                "signalCases": total_cases,
                "aiDecisions": total_decisions,
                "pendingDecisions": pending,
                "byChannel": by_channel,
                "validationByHorizon": {
                    horizon: self._decision_validation_stats(conn, strategy_version, horizon)
                    for horizon in ("15m", "60m")
                },
                "latestDecision": dict(latest) if latest else None,
                "realizedTradePnlIntegrated": False,
                "warning": "信号后价格表现不等于真实交易盈亏；当前版本不把它标记为实盘盈利经验。",
            }
        finally:
            conn.close()

    def retrieve_similar(self, *, side, entry_channel=None, dominant_trend=None,
                         setup15=None, trigger5=None, is_countertrend=None,
                         strategy_version=None, exclude_event_id=None, limit=5):
        conn = self._connect()
        try:
            rows = conn.execute("""
                SELECT * FROM signal_cases
                WHERE status='SIGNAL' AND side=?
                  AND (? IS NULL OR strategy_version=?)
                ORDER BY observed_at_ms DESC LIMIT 2000
            """, (side, strategy_version, strategy_version)).fetchall()
            ranked = []
            for row in rows:
                if exclude_event_id and row["source_event_id"] == exclude_event_id:
                    continue
                outcome = self._case_outcome(row, "15m")
                score = 0
                if entry_channel and row["entry_channel"] == entry_channel:
                    score += 5
                if dominant_trend and row["dominant_trend"] == dominant_trend:
                    score += 2
                if setup15 and row["setup15"] == setup15:
                    score += 3
                if trigger5 and row["trigger5"] == trigger5:
                    score += 2
                if is_countertrend is not None and bool(row["is_countertrend"]) == bool(is_countertrend):
                    score += 1
                if outcome:
                    score += 1
                if score <= 0:
                    continue
                ranked.append((score, row, outcome))
            ranked.sort(key=lambda item: (item[0], item[1]["observed_at_ms"]), reverse=True)
            result = []
            for score, row, outcome in ranked[:max(1, min(int(limit), 10))]:
                result.append({
                    "eventId": row["source_event_id"],
                    "observedAtMs": row["observed_at_ms"],
                    "side": row["side"],
                    "entryChannel": row["entry_channel"],
                    "dominantTrend": row["dominant_trend"],
                    "setup15": row["setup15"],
                    "trigger5": row["trigger5"],
                    "isCountertrend": bool(row["is_countertrend"]),
                    "qualityScore": row["quality_score"],
                    "forward15mOutcome": outcome,
                    "similarityScore": score,
                })
            return result
        finally:
            conn.close()

    def _call_deepseek(self, context):
        if not self.api_key:
            raise RuntimeError("DEEPSEEK_API_KEY_NOT_CONFIGURED")
        system = (
            "你是 BTCUSDC 永续合约的交易研究助手，不是交易执行器。"
            "只能依据输入的当前数据和历史案例分析；不得编造历史数据、胜率或成交结果。"
            "历史 signal audit 是信号后的价格表现，不是真实成交盈亏。"
            "若提供realizedTradePerformance，它仅代表完全闭合且精确归因的真实仓位周期净值（已实现盈亏减USDC手续费，不含资金费率）；不可与信号方向胜率混为一谈。"
            "样本不足或归因覆盖率不足时必须明确说明不确定性。不要建议修改杠杆、保证金、补仓、TP或SL。"
            "必须返回一个完整、可解析的 JSON 对象，不得使用 Markdown 代码围栏、前后缀说明或注释。"
            "JSON 必须包含 action、confidence、rationale、risk_flags、supporting_case_ids、invalidation_conditions。"
            "格式示例：{\"action\":\"WAIT\",\"confidence\":0.5,"
            "\"rationale\":\"依据与不确定性\",\"risk_flags\":[],"
            "\"supporting_case_ids\":[],\"invalidation_conditions\":[]}。"
            "action 只能是 BUY、SELL、WAIT；confidence 必须是 0 到 1 的数字；"
            "其余三个列表字段必须是 JSON 数组。证据不足时 action 必须为 WAIT。"
        )
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": "请分析下面的当前候选信号，并严格按系统消息中的 JSON 示例输出完整 JSON 对象。\n" + _json(context)},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": 2400,
        }
        request = urllib.request.Request(
            "https://api.deepseek.com/chat/completions",
            data=_json(body).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            response = self.opener(request, timeout=25)
            payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError("DEEPSEEK_HTTP_" + str(exc.code)) from None
        except urllib.error.URLError:
            raise RuntimeError("DEEPSEEK_NETWORK_ERROR") from None
        choices = payload.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else {}
        finish_reason = str(choice.get("finish_reason") or "").lower()
        message = choice.get("message") or {}
        content = message.get("content") if isinstance(message, dict) else None
        if finish_reason == "length":
            raise RuntimeError("DEEPSEEK_OUTPUT_TRUNCATED")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("DEEPSEEK_EMPTY_RESPONSE")
        candidate_json = content.strip()
        if candidate_json.startswith("\`\`\`"):
            candidate_json = candidate_json.split("\n", 1)[-1]
            if candidate_json.rstrip().endswith("\`\`\`"):
                candidate_json = candidate_json.rstrip()[:-3].strip()
        try:
            parsed = json.loads(candidate_json)
        except ValueError:
            # Some compatible endpoints wrap an otherwise valid JSON object in text.
            start, end = candidate_json.find("{"), candidate_json.rfind("}")
            if start < 0 or end <= start:
                raise RuntimeError("DEEPSEEK_INVALID_JSON") from None
            try:
                parsed = json.loads(candidate_json[start:end + 1])
            except ValueError:
                raise RuntimeError("DEEPSEEK_INVALID_JSON") from None
        if not isinstance(parsed, dict):
            raise RuntimeError("DEEPSEEK_INVALID_JSON_OBJECT")
        action = str(parsed.get("action") or "WAIT").upper()
        if action not in ("BUY", "SELL", "WAIT"):
            action = "WAIT"
        confidence = _number(parsed.get("confidence"))
        if confidence is not None:
            confidence = max(0.0, min(1.0, confidence))
        parsed["action"] = action
        parsed["confidence"] = confidence
        parsed["rationale"] = str(parsed.get("rationale") or "")[:2000]
        risk_flags = parsed.get("risk_flags")
        evidence_ids = parsed.get("supporting_case_ids")
        invalidations = parsed.get("invalidation_conditions")
        parsed["risk_flags"] = [str(x)[:300] for x in risk_flags[:10]] if isinstance(risk_flags, list) else []
        parsed["supporting_case_ids"] = [
            str(x)[:100] for x in evidence_ids[:10]
        ] if isinstance(evidence_ids, list) else []
        parsed["invalidation_conditions"] = [
            str(x)[:300] for x in invalidations[:10]
        ] if isinstance(invalidations, list) else []
        return parsed

    def analyze_signal(self, event, market_context=None, scan_context=None, now_ms=None):
        now_ms = int(self.clock() if now_ms is None else now_ms)
        event_id = event["source_event_id"]
        snapshot = json.loads(event["snapshot_json"] or "{}")
        diagnostic = snapshot.get("sideDiagnostic") or {}
        candidate = diagnostic.get("signal") or snapshot.get("rawCandidate") or {}
        side = event["side"]
        channel = event["entry_channel"]
        similar = self.retrieve_similar(
            side=side,
            entry_channel=channel,
            dominant_trend=event["dominant_trend"],
            setup15=event["setup15"],
            trigger5=event["trigger5"],
            is_countertrend=bool(event["is_countertrend"]),
            strategy_version=event["strategy_version"],
            exclude_event_id=event_id,
        )
        try:
            reconciler = self.trade_reconciler or BinanceTradeReconciler()
            reconciliation = reconciler.summary(event["symbol"])
            channel_key = str(event["strategy_version"])+"::"+str(channel or "")
            actual_channel_performance = (reconciliation.get("byEntryChannel") or {}).get(channel_key)
        except Exception as recon_exc:
            reconciliation = {"ok":False,"errorClass":type(recon_exc).__name__}
            actual_channel_performance = None
        conn = self._connect()
        decision_id = uuid.uuid4().hex
        try:
            with conn:
                cursor = conn.execute("""
                    INSERT OR IGNORE INTO ai_decisions (
                        decision_id,source_event_id,created_at_ms,model,prompt_version,
                        candidate_side,observed_price,status
                    ) VALUES (?,?,?,?,?,?,?,'PENDING')
                """, (
                    decision_id, event_id, now_ms, self.model, PROMPT_VERSION,
                    side, _number(market_context.get("markPrice") if market_context else None)
                    or _number(event["signal_price"]),
                ))
                if cursor.rowcount == 0:
                    previous = conn.execute("""
                        SELECT status,retry_count,next_retry_at_ms,created_at_ms
                        FROM ai_decisions WHERE source_event_id=?
                    """, (event_id,)).fetchone()
                    if not previous or previous["status"] not in ("API_ERROR", "PENDING"):
                        return {"status": "ALREADY_PROCESSED", "eventId": event_id}
                    retry_count = int(previous["retry_count"] or 0)
                    retry_at = previous["next_retry_at_ms"]
                    previous_status = previous["status"]
                    if retry_count >= MAX_API_RETRIES:
                        return {"status": "RETRY_LIMIT_REACHED", "eventId": event_id,
                                "retryCount": retry_count}
                    if previous_status == "API_ERROR" and retry_at is not None and int(retry_at) > now_ms:
                        return {"status": "RETRY_DEFERRED", "eventId": event_id,
                                "retryAtMs": int(retry_at), "retryCount": retry_count}
                    if previous_status == "PENDING" and now_ms - int(previous["created_at_ms"] or now_ms) < PENDING_STALE_MS:
                        return {"status": "PROCESSING", "eventId": event_id,
                                "retryCount": retry_count}
                    conn.execute("""
                        UPDATE ai_decisions SET status='PENDING',created_at_ms=?,model=?,
                            prompt_version=?,observed_price=?,error_code=NULL,
                            next_retry_at_ms=NULL,retry_count=retry_count+1
                        WHERE source_event_id=? AND status=?
                    """, (now_ms,self.model,PROMPT_VERSION,
                          _number(market_context.get("markPrice") if market_context else None)
                          or _number(event["signal_price"]),event_id,previous_status))
            context = {
                "symbol": event["symbol"],
                "strategyVersion": event["strategy_version"],
                "candidate": {
                    "side": side,
                    "entryChannel": channel,
                    "dominantTrend": event["dominant_trend"],
                    "setup15": event["setup15"],
                    "trigger5": event["trigger5"],
                    "isCountertrend": bool(event["is_countertrend"]),
                    "qualityScore": event["quality_score"],
                    "signalPrice": event["signal_price"],
                    "observedAtMs": event["observed_at_ms"],
                    "diagnostic": diagnostic,
                    "rawCandidate": candidate,
                },
                "currentMarket": market_context or {},
                "currentStrategyScan": scan_context or {},
                "historicalStatistics": self._stats(
                    conn, side=side, channel=channel,
                    strategy_version=event["strategy_version"],
                ),
                "similarHistoricalCases": similar,
                "realizedTradePerformance": {
                    # Do not let the model learn from a partial reconstruction:
                    # e.g. an open position whose entry predates Binance's 90-day window.
                    "available": bool(actual_channel_performance) and reconciliation.get("cycleRebuildComplete") is True,
                    "strategyVersion": event["strategy_version"],
                    "entryChannel": channel,
                    "closedCycleStatistics": (
                        actual_channel_performance
                        if reconciliation.get("cycleRebuildComplete") is True else None
                    ),
                    "totalClosedCycles": reconciliation.get("closedCycles"),
                    "attributedClosedCycles": reconciliation.get("attributedClosedCycles"),
                    "unattributedClosedCycles": reconciliation.get("unattributedClosedCycles"),
                    "cycleRebuildComplete": reconciliation.get("cycleRebuildComplete"),
                    "anomalyCount": reconciliation.get("anomalyCount"),
                    "coverageStartMs": reconciliation.get("coverageStartMs"),
                    "lastSyncAtMs": reconciliation.get("lastSyncAtMs"),
                    "cyclesWithUnconvertedCommission": reconciliation.get("cyclesWithUnconvertedCommission"),
                    "metricDefinition": "exchange userTrades realizedPnl minus USDC commissions for fully closed, exactly attributed position cycles; excludes funding",
                    "fundingAllocatedToCycle": False,
                    "warning": (
                        "Reconciliation contains incomplete or anomalous fill cycles; do not use realized channel statistics."
                        if reconciliation.get("cycleRebuildComplete") is not True
                        else "No channel edge is inferred when exact order-to-signal attribution is unavailable."
                    ),
                },
                "constraints": {
                    "researchOnly": True,
                    "mayExecuteOrders": False,
                    "signalOutcomeIsNotRealizedPnl": True,
                    "doNotChangeTradingRules": True,
                },
            }
            with conn:
                conn.execute(
                    "UPDATE ai_decisions SET context_json=? WHERE source_event_id=?",
                    (_json(context), event_id),
                )
            try:
                result = self._call_deepseek(context)
                allowed_case_ids = {item["eventId"] for item in similar}
                result["supporting_case_ids"] = [
                    case_id for case_id in result["supporting_case_ids"]
                    if case_id in allowed_case_ids
                ]
            except Exception as exc:
                with conn:
                    retry_row = conn.execute(
                        "SELECT retry_count FROM ai_decisions WHERE source_event_id=?",
                        (event_id,),
                    ).fetchone()
                    retry_count = int(retry_row["retry_count"] or 0) if retry_row else 0
                    retry_delay = min(API_RETRY_BASE_MS * (2 ** retry_count), API_RETRY_MAX_MS)
                    retry_at = now_ms + retry_delay
                    conn.execute("""
                        UPDATE ai_decisions SET status='API_ERROR',error_code=?,next_retry_at_ms=?
                        WHERE source_event_id=?
                    """, (str(exc)[:100], retry_at, event_id))
                return {"status": "API_ERROR", "eventId": event_id,
                        "error": str(exc)[:100], "retryAtMs": retry_at,
                        "retryCount": retry_count}
            with conn:
                conn.execute("""
                    UPDATE ai_decisions SET status='ANALYZED',action=?,confidence=?,
                        rationale=?,risk_flags_json=?,evidence_json=?,response_json=?,error_code=NULL
                    WHERE source_event_id=?
                """, (
                    result["action"], result["confidence"], result["rationale"],
                    _json(result["risk_flags"]), _json(result["supporting_case_ids"]),
                    _json(result), event_id,
                ))
            return {"status": "ANALYZED", "eventId": event_id, "action": result["action"]}
        finally:
            conn.close()

    def validate_decisions(self, mark_price, now_ms=None):
        now_ms = int(self.clock() if now_ms is None else now_ms)
        price = _number(mark_price)
        if price is None or price <= 0:
            return 0
        conn = self._connect()
        updated = 0
        try:
            rows = conn.execute("""
                SELECT * FROM ai_decisions WHERE status='ANALYZED'
                ORDER BY created_at_ms DESC LIMIT 500
            """).fetchall()
            with conn:
                for row in rows:
                    if row["observed_price"] is None or row["observed_price"] <= 0:
                        continue
                    elapsed = now_ms - int(row["created_at_ms"])
                    for label, horizon_ms in HORIZONS:
                        column = "validation_" + label + "_json"
                        if row[column] or elapsed < horizon_ms:
                            continue
                        raw = (price / float(row["observed_price"]) - 1.0) * 100.0
                        candidate_direction = 1.0 if row["candidate_side"] == "BUY" else -1.0
                        action = row["action"]
                        action_direction = (1.0 if action == "BUY" else -1.0 if action == "SELL" else 0.0)
                        validation = {
                            "status": "SAMPLED",
                            "sampledAtMs": now_ms,
                            "elapsedMs": elapsed,
                            "rawPriceChangePct": round(raw, 6),
                            "candidateDirectionalChangePct": round(raw * candidate_direction, 6),
                            "aiActionDirectionalChangePct": round(raw * action_direction, 6)
                                if action_direction else None,
                            "aiAction": action,
                            "candidateSide": row["candidate_side"],
                            "metricDefinition": "forward mark-price movement only; not trade PnL",
                        }
                        conn.execute(
                            "UPDATE ai_decisions SET " + column + "=? WHERE decision_id=?",
                            (_json(validation), row["decision_id"]),
                        )
                        updated += 1
            return updated
        finally:
            conn.close()

    def process_once(self, market_context=None, scan_context=None, now_ms=None):
        now_ms = int(self.clock() if now_ms is None else now_ms)
        sync = self.sync_signal_cases(now_ms)
        market_context = market_context or {}
        mark = _number(market_context.get("markPrice"))
        validated = self.validate_decisions(mark, now_ms) if market_context.get("fresh") else 0
        if not self.api_key or not market_context.get("fresh") or mark is None:
            return {"sync": sync, "validated": validated, "analysis": "SKIPPED",
                    "reason": "API_KEY_MISSING_OR_MARKET_STALE"}
        strategy_version = (
            scan_context.get("strategyVersion")
            if isinstance(scan_context, dict) else None
        )
        conn = self._connect()
        try:
            event = conn.execute("""
                SELECT c.* FROM signal_cases c
                LEFT JOIN ai_decisions d ON d.source_event_id=c.source_event_id
                WHERE c.status='SIGNAL' AND c.observed_at_ms>=?
                  AND (d.source_event_id IS NULL OR
                       (d.status='API_ERROR' AND d.retry_count<?
                        AND COALESCE(d.next_retry_at_ms,0)<=?) OR
                       (d.status='PENDING' AND d.retry_count<?
                        AND d.created_at_ms<=?-?))
                  AND (? IS NULL OR c.strategy_version=?)
                ORDER BY c.observed_at_ms DESC LIMIT 1
            """, (now_ms - 10 * 60_000, MAX_API_RETRIES, now_ms,
                  MAX_API_RETRIES, now_ms, PENDING_STALE_MS,
                  strategy_version, strategy_version)).fetchone()
            if not event:
                return {"sync": sync, "validated": validated, "analysis": "NO_NEW_SIGNAL"}
            result = self.analyze_signal(dict(event), market_context, scan_context, now_ms)
            return {"sync": sync, "validated": validated, "analysis": result}
        finally:
            conn.close()
