"""Private, durable audit trail for BTCUSDC V4.2 signal diagnostics.

This module is deliberately separate from the live trading ledger. It only writes
research observations and never participates in order decisions.
"""
import hashlib
import json
import math
import os
import pathlib
import sqlite3
import time

DEFAULT_DB_PATH = "/var/lib/zl-futures-bot/signal-audit.sqlite3"
CHECKPOINTS = (
    ("1m", 60_000, 60_000),
    ("5m", 300_000, 90_000),
    ("15m", 900_000, 180_000),
    ("30m", 1_800_000, 300_000),
    ("60m", 3_600_000, 300_000),
)


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


class SignalAudit:
    """Record independent NEW/ADD signal events and sample forward-price outcomes."""

    def __init__(self, db_path=None):
        configured = db_path or os.getenv("SIGNAL_AUDIT_DB_PATH") or DEFAULT_DB_PATH
        self.db_path = pathlib.Path(configured)

    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS signal_events (
                event_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                strategy_version TEXT NOT NULL,
                observed_at_ms INTEGER NOT NULL,
                candle_15m_open_ms INTEGER NOT NULL,
                candle_5m_open_ms INTEGER NOT NULL,
                status TEXT NOT NULL,
                is_countertrend INTEGER NOT NULL,
                dominant_trend TEXT,
                entry_channel TEXT,
                setup15 TEXT,
                trigger5 TEXT,
                reason TEXT,
                quality_score REAL,
                signal_price REAL,
                observation_price REAL,
                high_since REAL,
                low_since REAL,
                last_price REAL,
                checkpoints_json TEXT NOT NULL DEFAULT '{}',
                next_checkpoint_ms INTEGER,
                snapshot_json TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_signal_events_pending
            ON signal_events(next_checkpoint_ms)
        """)
        conn.commit()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        return conn

    @staticmethod
    def _event_id(symbol, side, strategy_version, candle_15m_open_ms,
                  candle_5m_open_ms, entry_type=None):
        parts = (str(symbol), str(side), str(strategy_version),
                 str(candle_15m_open_ms), str(candle_5m_open_ms))
        if entry_type:
            parts += (str(entry_type).upper(),)
        raw = "|".join(parts)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _checkpoint(side, start_price, current_price, high, low, elapsed_ms, horizon_ms, now_ms):
        raw_change = (current_price / start_price - 1.0) * 100.0
        direction = 1.0 if side == "BUY" else -1.0
        directional_change = raw_change * direction
        if side == "BUY":
            mfe = max(0.0, (high / start_price - 1.0) * 100.0)
            mae = max(0.0, (1.0 - low / start_price) * 100.0)
        else:
            mfe = max(0.0, (1.0 - low / start_price) * 100.0)
            mae = max(0.0, (high / start_price - 1.0) * 100.0)
        return {
            "status": "SAMPLED",
            "targetElapsedMs": horizon_ms,
            "elapsedMs": elapsed_ms,
            "sampleLagMs": max(0, elapsed_ms - horizon_ms),
            "sampledAtMs": now_ms,
            "price": current_price,
            "rawChangePct": round(raw_change, 6),
            "directionalChangePct": round(directional_change, 6),
            "maxFavorableExcursionPct": round(mfe, 6),
            "maxAdverseExcursionPct": round(mae, 6),
            "highSinceSignal": high,
            "lowSinceSignal": low,
        }

    def record_scan(self, *, symbol, strategy_version, now_ms=None,
                    candle_15m_open_ms=None, candle_5m_open_ms=None,
                    price=None, side_diagnostics=None, raw_candidates_by_side=None,
                    execution_decisions=None, add_diagnostics=None):
        """Persist BUY/SELL diagnostics once per closed-candle pair and update outcomes.

        Duplicate polling cycles are ignored by a deterministic event key. Price
        checkpoints are the first scanner samples at/after the target horizon;
        missed windows are explicitly marked rather than fabricated.
        """
        now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        price = _number(price)
        candle_15m_open_ms = int(candle_15m_open_ms if candle_15m_open_ms is not None
                                 else (now_ms // 900_000) * 900_000)
        candle_5m_open_ms = int(candle_5m_open_ms if candle_5m_open_ms is not None
                                else (now_ms // 300_000) * 300_000)
        side_diagnostics = side_diagnostics or {}
        raw_candidates_by_side = raw_candidates_by_side or {}
        execution_decisions = execution_decisions or {}
        add_diagnostics = add_diagnostics or {}

        conn = self._connect()
        inserted = 0
        updated = 0
        try:
            with conn:
                for side in ("BUY", "SELL"):
                    diagnostic = dict(side_diagnostics.get(side) or {})
                    raw_candidate = raw_candidates_by_side.get(side)
                    selected_candidate = diagnostic.get("signal") or raw_candidate or {}
                    decision = execution_decisions.get(side) or {}
                    add_diagnostic = add_diagnostics.get(side) or {}
                    event_id = self._event_id(symbol, side, strategy_version,
                                              candle_15m_open_ms, candle_5m_open_ms)
                    status = str(diagnostic.get("status") or
                                 ("SIGNAL" if selected_candidate else "WAIT"))
                    signal_price = _number((selected_candidate or {}).get("price"))
                    snapshot = {
                        "sideDiagnostic": diagnostic,
                        "rawCandidate": raw_candidate,
                        "executionDecision": decision,
                        "addEntryDiagnostic": add_diagnostic,
                    }
                    current = price
                    conn.execute("""
                        INSERT OR IGNORE INTO signal_events (
                            event_id, symbol, side, strategy_version, observed_at_ms,
                            candle_15m_open_ms, candle_5m_open_ms, status,
                            is_countertrend, dominant_trend, entry_channel, setup15,
                            trigger5, reason, quality_score, signal_price,
                            observation_price, high_since, low_since, last_price,
                            checkpoints_json, next_checkpoint_ms, snapshot_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', ?, ?)
                    """, (
                        event_id, str(symbol), side, str(strategy_version), now_ms,
                        candle_15m_open_ms, candle_5m_open_ms, status,
                        int(bool(diagnostic.get("isCountertrend",
                                                (selected_candidate or {}).get("isCountertrend", False)))),
                        diagnostic.get("dominantTrend") or (selected_candidate or {}).get("dominantTrend"),
                        diagnostic.get("entryChannel") or (selected_candidate or {}).get("entryChannel"),
                        diagnostic.get("setup15") or (selected_candidate or {}).get("setup15"),
                        diagnostic.get("trigger5") or (selected_candidate or {}).get("trigger5"),
                        str(diagnostic.get("reason") or "")[:1000],
                        _number(diagnostic.get("entryQualityScore")),
                        signal_price, current, current, current, current,
                        now_ms + CHECKPOINTS[0][1], _json(snapshot),
                    ))
                    inserted += max(0, conn.execute("SELECT changes()").fetchone()[0])

                    # A candle-pair event can first be observed as WAIT and
                    # become a valid SIGNAL later in the same 5m candle. The
                    # deterministic event key is intentionally stable, so
                    # promote that existing row exactly once when the signal
                    # first appears; reset the forward-price baseline to the
                    # actual signal observation rather than the earlier WAIT.
                    if status == "SIGNAL" and selected_candidate and signal_price is not None:
                        existing = conn.execute(
                            "SELECT status FROM signal_events WHERE event_id=?",
                            (event_id,),
                        ).fetchone()
                        if existing and existing["status"] != "SIGNAL":
                            conn.execute("""
                                UPDATE signal_events SET
                                    observed_at_ms=?, status='SIGNAL',
                                    is_countertrend=?, dominant_trend=?, entry_channel=?,
                                    setup15=?, trigger5=?, reason=?, quality_score=?,
                                    signal_price=?, observation_price=?, high_since=?,
                                    low_since=?, last_price=?, checkpoints_json='{}',
                                    next_checkpoint_ms=?, snapshot_json=?
                                WHERE event_id=?
                            """, (
                                now_ms,
                                int(bool(diagnostic.get("isCountertrend",
                                    (selected_candidate or {}).get("isCountertrend", False)))),
                                diagnostic.get("dominantTrend") or (selected_candidate or {}).get("dominantTrend"),
                                diagnostic.get("entryChannel") or (selected_candidate or {}).get("entryChannel"),
                                diagnostic.get("setup15") or (selected_candidate or {}).get("setup15"),
                                diagnostic.get("trigger5") or (selected_candidate or {}).get("trigger5"),
                                str(diagnostic.get("reason") or "")[:1000],
                                _number(diagnostic.get("entryQualityScore")),
                                signal_price, current, current, current, current,
                                now_ms + CHECKPOINTS[0][1], _json(snapshot), event_id,
                            ))
                            updated += max(0, conn.execute("SELECT changes()").fetchone()[0])

                # Record an independently eligible ADD candidate as its own
                # event. It must not collide with the NEW-entry event for the
                # same side/candle pair, because the two strategies have
                # different entry channels and order attribution.
                for side in ("BUY", "SELL"):
                    decision = execution_decisions.get(side) or {}
                    if decision.get("status") != "ENTRY_ELIGIBLE" or decision.get("entryType") != "ADD":
                        continue
                    add_diagnostic = dict(add_diagnostics.get(side) or {})
                    add_candidate = add_diagnostic.get("signal") or {}
                    if not add_candidate:
                        continue
                    add_event_id = self._event_id(
                        symbol, side, strategy_version, candle_15m_open_ms,
                        candle_5m_open_ms, entry_type="ADD")
                    add_channel = (add_candidate.get("entryChannel")
                                   or add_candidate.get("entry_channel")
                                   or add_candidate.get("setup")
                                   or "INDEPENDENT_ADD_SIGNAL_V2")
                    add_snapshot_diagnostic = {
                        **add_diagnostic,
                        "status": "SIGNAL",
                        "signal": add_candidate,
                        "entryChannel": add_channel,
                        "entry_type": "ADD",
                    }
                    add_snapshot = {
                        "sideDiagnostic": add_snapshot_diagnostic,
                        "rawCandidate": add_candidate,
                        "executionDecision": decision,
                        "addEntryDiagnostic": add_diagnostic,
                        "entryType": "ADD",
                    }
                    conn.execute("""
                        INSERT OR IGNORE INTO signal_events (
                            event_id,symbol,side,strategy_version,observed_at_ms,
                            candle_15m_open_ms,candle_5m_open_ms,status,
                            is_countertrend,dominant_trend,entry_channel,setup15,
                            trigger5,reason,quality_score,signal_price,
                            observation_price,high_since,low_since,last_price,
                            checkpoints_json,next_checkpoint_ms,snapshot_json
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, '{}',?,?)
                    """, (
                        add_event_id, str(symbol), side, str(strategy_version), now_ms,
                        candle_15m_open_ms, candle_5m_open_ms, "SIGNAL",
                        int(bool(add_candidate.get("isCountertrend", False))),
                        add_candidate.get("dominantTrend"),
                        add_channel,
                        add_candidate.get("setup15"),
                        add_candidate.get("trigger5"),
                        str(add_diagnostic.get("reason") or "独立补仓信号及执行资格通过")[:1000],
                        _number(add_candidate.get("entryQualityScore")),
                        _number(add_candidate.get("price")),
                        current, current, current, current,
                        now_ms + CHECKPOINTS[0][1], _json(add_snapshot),
                    ))
                    inserted += max(0, conn.execute("SELECT changes()").fetchone()[0])

                # Update the price path for active one-hour windows. Rows left
                # overdue after a process outage are finalized as MISSED.
                rows = conn.execute("""
                    SELECT * FROM signal_events
                    WHERE observed_at_ms >= ?
                       OR (next_checkpoint_ms IS NOT NULL AND next_checkpoint_ms <= ?)
                    ORDER BY observed_at_ms DESC
                    LIMIT 2000
                """, (now_ms - CHECKPOINTS[-1][1], now_ms)).fetchall()
                for row in rows:
                    elapsed = max(0, now_ms - int(row["observed_at_ms"]))
                    start = _number(row["observation_price"])
                    high = _number(row["high_since"])
                    low = _number(row["low_since"])
                    last = _number(row["last_price"])
                    if price is not None and start is not None and elapsed <= CHECKPOINTS[-1][1]:
                        high = price if high is None else max(high, price)
                        low = price if low is None else min(low, price)
                        last = price
                    checkpoints = json.loads(row["checkpoints_json"] or "{}")
                    for label, horizon_ms, tolerance_ms in CHECKPOINTS:
                        if label in checkpoints or elapsed < horizon_ms:
                            continue
                        if (price is None or start is None or high is None or low is None
                                or elapsed > horizon_ms + tolerance_ms):
                            checkpoints[label] = {
                                "status": "MISSED",
                                "targetElapsedMs": horizon_ms,
                                "elapsedMs": elapsed,
                                "sampledAtMs": now_ms,
                                "reason": "价格采样间隔超过该时间窗口容许范围",
                            }
                        else:
                            checkpoints[label] = self._checkpoint(
                                row["side"], start, price, high, low,
                                elapsed, horizon_ms, now_ms)
                    pending = [horizon for label, horizon, _ in CHECKPOINTS
                               if label not in checkpoints]
                    next_checkpoint = (int(row["observed_at_ms"]) + min(pending)
                                       if pending else None)
                    conn.execute("""
                        UPDATE signal_events
                        SET high_since=?, low_since=?, last_price=?,
                            checkpoints_json=?, next_checkpoint_ms=?
                        WHERE event_id=?
                    """, (high, low, last, _json(checkpoints), next_checkpoint, row["event_id"]))
                    updated += 1
            return {"inserted": inserted, "updated": updated,
                    "db_path": str(self.db_path)}
        finally:
            conn.close()
