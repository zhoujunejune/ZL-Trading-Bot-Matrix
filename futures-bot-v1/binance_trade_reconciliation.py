"""Read-only Binance USD-M fill and funding reconciliation for BTCUSDC.

No order endpoints are called. Exchange fills are the source of realized PnL and
commissions; funding is reported separately because Binance income rows do not
reliably identify LONG/SHORT positionSide for safe per-cycle allocation.
"""
import json
import os
import pathlib
import sqlite3
import time

DEFAULT_DB = "/var/lib/zl-futures-bot/binance-trade-reconciliation.sqlite3"
DAY_MS = 86_400_000
MAX_WINDOW_MS = 7 * DAY_MS
MAX_ROWS = 1000
ASSET = "USDC"


def _f(value):
    try:
        result = float(value or 0)
        return result if result == result and abs(result) != float("inf") else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0

def _exchange_number(value, field, *, positive=False, nonnegative=False):
    """Parse exchange accounting data strictly; never turn malformed values into zero."""
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError("BINANCE_FILL_NUMERIC_FIELD_INVALID:" + field) from None
    if result != result or abs(result) == float("inf"):
        raise RuntimeError("BINANCE_FILL_NUMERIC_FIELD_INVALID:" + field)
    if positive and result <= 0:
        raise RuntimeError("BINANCE_FILL_NUMERIC_FIELD_OUT_OF_RANGE:" + field)
    if nonnegative and result < 0:
        raise RuntimeError("BINANCE_FILL_NUMERIC_FIELD_OUT_OF_RANGE:" + field)
    return result


def _exchange_timestamp(value, field):
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError("BINANCE_FILL_TIMESTAMP_INVALID:" + field) from None
    if result <= 0:
        raise RuntimeError("BINANCE_FILL_TIMESTAMP_INVALID:" + field)
    return result


class BinanceTradeReconciler:
    def __init__(self, db_path=None, clock=None):
        self.db_path = pathlib.Path(db_path or os.getenv("BINANCE_RECON_DB_PATH") or DEFAULT_DB)
        self.clock = clock or (lambda: int(time.time() * 1000))
        self._schema()

    def _connect(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=8)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=8000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        return conn

    def _schema(self):
        conn = self._connect()
        try:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS fills(
                    symbol TEXT NOT NULL, trade_id TEXT NOT NULL, order_id TEXT,
                    time_ms INTEGER NOT NULL, side TEXT NOT NULL, position_side TEXT NOT NULL,
                    qty REAL NOT NULL, price REAL NOT NULL, realized_pnl REAL NOT NULL,
                    commission REAL NOT NULL, commission_asset TEXT, raw_json TEXT NOT NULL,
                    source_event_id TEXT, strategy_version TEXT, entry_channel TEXT, entry_type TEXT,
                    PRIMARY KEY(symbol, trade_id)
                );
                CREATE INDEX IF NOT EXISTS idx_fills_time ON fills(symbol,time_ms);
                CREATE TABLE IF NOT EXISTS trade_signal_links(
                    symbol TEXT NOT NULL, order_id TEXT NOT NULL, position_side TEXT NOT NULL,
                    source_event_id TEXT NOT NULL, strategy_version TEXT, entry_channel TEXT,
                    entry_type TEXT, created_at_ms INTEGER NOT NULL,
                    PRIMARY KEY(symbol,order_id)
                );
                CREATE TABLE IF NOT EXISTS funding(
                    symbol TEXT NOT NULL, tran_id TEXT NOT NULL, time_ms INTEGER NOT NULL,
                    income REAL NOT NULL, asset TEXT, raw_json TEXT NOT NULL,
                    PRIMARY KEY(symbol,tran_id)
                );
                CREATE INDEX IF NOT EXISTS idx_funding_time ON funding(symbol,time_ms);
                CREATE TABLE IF NOT EXISTS recon_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            """)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(fills)")}
            for name, sql_type in (("source_event_id","TEXT"),("strategy_version","TEXT"),
                                   ("entry_channel","TEXT"),("entry_type","TEXT")):
                if name not in columns:
                    conn.execute("ALTER TABLE fills ADD COLUMN "+name+" "+sql_type)
            conn.commit()
        finally:
            conn.close()

    def record_signal_link(self, *, symbol, order_id, position_side, source_event_id,
                           strategy_version, entry_channel, entry_type, created_at_ms=None):
        """Persist exact order-to-signal linkage immediately after a confirmed fill."""
        if not order_id or not source_event_id or position_side not in ("LONG","SHORT"):
            return False
        conn = self._connect()
        try:
            with conn:
                conn.execute("""
                    INSERT INTO trade_signal_links
                    (symbol,order_id,position_side,source_event_id,strategy_version,
                     entry_channel,entry_type,created_at_ms)
                    VALUES(?,?,?,?,?,?,?,?)
                    ON CONFLICT(symbol,order_id) DO UPDATE SET
                      source_event_id=excluded.source_event_id,
                      strategy_version=excluded.strategy_version,
                      entry_channel=excluded.entry_channel,
                      entry_type=excluded.entry_type
                """, (symbol,str(order_id),position_side,source_event_id,strategy_version,
                      entry_channel,entry_type,int(self.clock() if created_at_ms is None else created_at_ms)))
                # If the exchange fill was synchronized before its order link was
                # persisted, backfill it immediately without waiting for another
                # Binance history query (or relying on the two-hour overlap).
                conn.execute("""
                    UPDATE fills SET source_event_id=?,strategy_version=?,
                        entry_channel=?,entry_type=?
                    WHERE symbol=? AND order_id=?
                """, (source_event_id,strategy_version,entry_channel,entry_type,
                      symbol,str(order_id)))
            return True
        finally:
            conn.close()

    def _windows(self, api, path, params, start_ms, end_ms, *, funding=False, depth=0):
        """Split saturated windows so a 1000-row response is never silently truncated."""
        if depth > 18:
            raise RuntimeError("BINANCE_HISTORY_WINDOW_SATURATED")
        query = dict(params, startTime=int(start_ms), endTime=int(end_ms), limit=MAX_ROWS)
        rows = api.call("GET", path, query, signed=True)
        if not isinstance(rows, list):
            raise RuntimeError("BINANCE_HISTORY_RESPONSE_INVALID")
        if len(rows) < MAX_ROWS:
            return rows
        if end_ms - start_ms <= 1000:
            raise RuntimeError("BINANCE_HISTORY_WINDOW_SATURATED")
        mid = (start_ms + end_ms) // 2
        left = self._windows(api, path, params, start_ms, mid, funding=funding, depth=depth+1)
        right = self._windows(api, path, params, mid+1, end_ms, funding=funding, depth=depth+1)
        return left + right

    def sync(self, api, symbol="BTCUSDC", now_ms=None, lookback_days=90):
        """Incremental read-only sync; align backfill to the 3-month income-history limit."""
        now_ms = int(self.clock() if now_ms is None else now_ms)
        symbol = str(symbol).upper()
        conn = self._connect()
        try:
            row = conn.execute("SELECT value FROM recon_meta WHERE key=?", (symbol+":last_sync_ms",)).fetchone()
            initial = row is None
            start_ms = max(now_ms - min(int(lookback_days), 90) * DAY_MS,
                           int(row["value"]) - 2 * 60 * 60 * 1000 if row else 0)
        finally:
            conn.close()
        fills, funding = [], []
        cursor = start_ms
        while cursor <= now_ms:
            end = min(now_ms, cursor + MAX_WINDOW_MS - 1)
            fills.extend(self._windows(api, "/fapi/v1/userTrades", {"symbol": symbol},
                                       cursor, end))
            funding.extend(self._windows(api, "/fapi/v1/income",
                                         {"symbol": symbol, "incomeType": "FUNDING_FEE"},
                                         cursor, end, funding=True))
            cursor = end + 1
        conn = self._connect()
        try:
            link_rows = conn.execute("SELECT * FROM trade_signal_links WHERE symbol=?", (symbol,)).fetchall()
            links = {str(x["order_id"]): dict(x) for x in link_rows}
            with conn:
                for row in fills:
                    if row.get("symbol", symbol) != symbol:
                        continue
                    required_fields=("id","time","side","positionSide","qty","price","realizedPnl","commission")
                    missing=[name for name in required_fields if row.get(name) is None]
                    if missing:
                        raise RuntimeError("BINANCE_FILL_ROW_MISSING_REQUIRED_FIELDS:"+",".join(missing))
                    trade_id = row.get("id")
                    try:
                        int(trade_id)
                    except (TypeError,ValueError,OverflowError):
                        raise RuntimeError("BINANCE_FILL_TRADE_ID_INVALID")
                    fill_time = _exchange_timestamp(row.get("time"), "time")
                    qty = _exchange_number(row.get("qty"), "qty", positive=True)
                    price = _exchange_number(row.get("price"), "price", positive=True)
                    realized_pnl = _exchange_number(row.get("realizedPnl"), "realizedPnl")
                    commission = _exchange_number(row.get("commission"), "commission", nonnegative=True)
                    pos_side = str(row.get("positionSide") or "").upper()
                    side = str(row.get("side") or "").upper()
                    if pos_side not in ("LONG", "SHORT") or side not in ("BUY", "SELL"):
                        raise RuntimeError("BINANCE_FILL_SIDE_OR_POSITION_SIDE_INVALID")
                    order_id = str(row.get("orderId") or "")
                    link = links.get(order_id) or {}
                    conn.execute("""
                        INSERT INTO fills
                        (symbol,trade_id,order_id,time_ms,side,position_side,qty,price,
                         realized_pnl,commission,commission_asset,raw_json,source_event_id,
                         strategy_version,entry_channel,entry_type)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(symbol,trade_id) DO UPDATE SET
                          source_event_id=COALESCE(excluded.source_event_id,fills.source_event_id),
                          strategy_version=COALESCE(excluded.strategy_version,fills.strategy_version),
                          entry_channel=COALESCE(excluded.entry_channel,fills.entry_channel),
                          entry_type=COALESCE(excluded.entry_type,fills.entry_type)
                    """, (symbol, str(trade_id), order_id,
                          fill_time, side, pos_side, qty,
                          price, realized_pnl,
                          commission, (row.get("commissionAsset") or "UNKNOWN"),
                          json.dumps(row, separators=(",", ":"), default=str),
                          link.get("source_event_id"),link.get("strategy_version"),
                          link.get("entry_channel"),link.get("entry_type")))
                for row in funding:
                    if row.get("symbol", symbol) != symbol:
                        continue
                    tran_id = row.get("tranId")
                    if tran_id is None:
                        raise RuntimeError("BINANCE_FUNDING_ROW_MISSING_TRAN_ID")
                    funding_time = _exchange_timestamp(row.get("time"), "funding.time")
                    funding_income = _exchange_number(row.get("income"), "funding.income")
                    if not row.get("asset"):
                        raise RuntimeError("BINANCE_FUNDING_ROW_MISSING_ASSET")
                    conn.execute("""
                        INSERT OR IGNORE INTO funding
                        (symbol,tran_id,time_ms,income,asset,raw_json) VALUES(?,?,?,?,?,?)
                    """, (symbol, str(tran_id), funding_time,
                          funding_income, row.get("asset"),
                          json.dumps(row, separators=(",", ":"), default=str)))
                if initial:
                    conn.execute("""
                        INSERT INTO recon_meta(key,value) VALUES(?,?)
                        ON CONFLICT(key) DO NOTHING
                    """, (symbol+":coverage_start_ms", str(start_ms)))
                conn.execute("""
                    INSERT INTO recon_meta(key,value) VALUES(?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """, (symbol+":last_sync_ms", str(now_ms)))
                conn.execute("""
                    INSERT INTO recon_meta(key,value) VALUES(?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value
                """, (symbol+":last_sync_at", str(now_ms)))
            return {"ok": True, "symbol": symbol, "fillsFetched": len(fills),
                    "fundingFetched": len(funding), "initialBackfill": initial,
                    "coverageStartMs": start_ms, "coverageEndMs": now_ms}
        finally:
            conn.close()

    @staticmethod
    def rebuild_cycles(fills):
        """Rebuild HEDGE LONG/SHORT cycles from ordered fills; preserve partial closes/adds."""
        cycles, active, anomalies = [], {}, []
        normalized = []
        for source in fills:
            row = dict(source)
            row["trade_id"] = str(row.get("trade_id", row.get("id", "")))
            row["time_ms"] = int(row.get("time_ms", row.get("time", 0)) or 0)
            row["position_side"] = str(row.get("position_side", row.get("positionSide", ""))).upper()
            row["realized_pnl"] = row.get("realized_pnl", row.get("realizedPnl", 0))
            row["commission_asset"] = str(row.get("commission_asset", row.get("commissionAsset")) or "UNKNOWN").upper()
            row["order_id"] = str(row.get("order_id", row.get("orderId", "")) or "")
            if row["position_side"] not in ("LONG", "SHORT"):
                anomalies.append({"tradeId": row["trade_id"], "reason": "UNKNOWN_POSITION_SIDE"})
                continue
            normalized.append(row)
        for fill in sorted(normalized, key=lambda x: (int(x["time_ms"]), int(x["trade_id"]))):
            key = (fill["symbol"], fill["position_side"])
            opening_side = "BUY" if fill["position_side"] == "LONG" else "SELL"
            qty, price = _f(fill["qty"]), _f(fill["price"])
            if qty <= 0 or price <= 0:
                anomalies.append({"tradeId": fill["trade_id"], "reason": "INVALID_FILL"})
                continue
            cycle = active.get(key)
            if fill["side"] == opening_side:
                if cycle is None:
                    cycle = {"cycleId": fill["symbol"]+":"+fill["position_side"]+":"+str(fill["trade_id"]),
                             "symbol": fill["symbol"], "positionSide": fill["position_side"],
                             "openedAtMs": int(fill["time_ms"]), "closedAtMs": None,
                             "entryQty": 0.0, "remainingQty": 0.0, "entryQuote": 0.0,
                             "realizedPnl": 0.0, "commission": 0.0,
                             "commissionUnconverted": 0.0, "entryTradeIds": [], "exitTradeIds": [],
                             "entryOrderIds": [], "entrySignals": []}
                    active[key] = cycle
                cycle["entryQty"] += qty
                cycle["remainingQty"] += qty
                cycle["entryQuote"] += qty * price
                cycle["entryTradeIds"].append(str(fill["trade_id"]))
                if fill.get("order_id") and fill["order_id"] not in cycle["entryOrderIds"]:
                    cycle["entryOrderIds"].append(fill["order_id"])
                if fill.get("source_event_id"):
                    signal_link = {"sourceEventId":fill["source_event_id"],
                                   "strategyVersion":fill.get("strategy_version"),
                                   "entryChannel":fill.get("entry_channel"),
                                   "entryType":fill.get("entry_type"),
                                   "orderId":fill.get("order_id")}
                    if signal_link not in cycle["entrySignals"]:
                        cycle["entrySignals"].append(signal_link)
                if fill["commission_asset"] == ASSET:
                    cycle["commission"] += _f(fill["commission"])
                else:
                    cycle["commissionUnconverted"] += _f(fill["commission"])
            else:
                if cycle is None or cycle["remainingQty"] <= 1e-12:
                    anomalies.append({"tradeId": fill["trade_id"], "reason": "ORPHAN_REDUCE_FILL"})
                    continue
                if qty > cycle["remainingQty"] + 1e-9:
                    anomalies.append({"tradeId": fill["trade_id"], "reason": "REDUCE_EXCEEDS_OPEN_QTY"})
                    continue
                cycle["remainingQty"] = max(0.0, cycle["remainingQty"] - qty)
                cycle["realizedPnl"] += _f(fill["realized_pnl"])
                if fill["commission_asset"] == ASSET:
                    cycle["commission"] += _f(fill["commission"])
                else:
                    cycle["commissionUnconverted"] += _f(fill["commission"])
                cycle["exitTradeIds"].append(str(fill["trade_id"]))
                if cycle["remainingQty"] <= 1e-9:
                    cycle["remainingQty"] = 0.0
                    cycle["closedAtMs"] = int(fill["time_ms"])
                    cycles.append(cycle)
                    active.pop(key, None)
        for cycle in active.values():
            cycles.append(cycle)
        for cycle in cycles:
            cycle["averageEntryPrice"] = (cycle["entryQuote"] / cycle["entryQty"]
                                          if cycle["entryQty"] else None)
            cycle["closed"] = cycle["remainingQty"] <= 1e-9
            cycle["netBeforeFunding"] = (
                cycle["realizedPnl"] - cycle["commission"]
                if cycle["commissionUnconverted"] <= 1e-12 else None)
        return cycles, anomalies

    def summary(self, symbol="BTCUSDC"):
        conn = self._connect()
        try:
            fills = [dict(x) for x in conn.execute(
                "SELECT * FROM fills WHERE symbol=? ORDER BY time_ms,CAST(trade_id AS INTEGER)",
                (symbol,)).fetchall()]
            fund = [dict(x) for x in conn.execute(
                "SELECT * FROM funding WHERE symbol=? ORDER BY time_ms", (symbol,)).fetchall()]
            meta = {x["key"]: x["value"] for x in conn.execute(
                "SELECT key,value FROM recon_meta WHERE key LIKE ?", (symbol+":%",)).fetchall()}
        finally:
            conn.close()
        cycles, anomalies = self.rebuild_cycles(fills)
        closed = [x for x in cycles if x["closed"]]
        # Include realized partial reductions and entry/exit commissions even
        # when the direction-level position cycle is still open.
        realized = sum(x["realizedPnl"] for x in cycles)
        commissions = sum(x["commission"] for x in cycles)
        known_net_cycles = [x for x in cycles if x["netBeforeFunding"] is not None]
        # Orphan reductions / invalid fills mean the retained history does not
        # reconstruct every position cycle. Never present a partial sum as a
        # complete account net result.
        cycle_rebuild_complete = not anomalies
        net_complete = len(known_net_cycles) == len(cycles) and cycle_rebuild_complete
        net = sum(x["netBeforeFunding"] for x in known_net_cycles)
        funding_total = sum(_f(x["income"]) for x in fund
                            if str(x.get("asset") or ASSET).upper() == ASSET)
        accounted_closed = [x for x in closed if x["netBeforeFunding"] is not None]
        wins = sum(x["netBeforeFunding"] > 0 for x in accounted_closed)
        by_channel = {}
        attributed = []
        for cycle in closed:
            if cycle["netBeforeFunding"] is None:
                continue
            signals = cycle.get("entrySignals") or []
            channels = {x.get("entryChannel") for x in signals if x.get("entryChannel")}
            versions = {x.get("strategyVersion") for x in signals if x.get("strategyVersion")}
            all_entry_orders_linked = (bool(cycle.get("entryOrderIds"))
                and len({x.get("orderId") for x in signals if x.get("orderId")}) == len(cycle["entryOrderIds"]))
            all_signal_metadata_complete = bool(signals) and all(
                x.get("entryChannel") and x.get("strategyVersion") for x in signals)
            if all_entry_orders_linked and all_signal_metadata_complete and len(channels)==1 and len(versions)==1:
                channel = next(iter(channels)); version = next(iter(versions))
                channel_key = version+"::"+channel
                item = by_channel.setdefault(channel_key, {"strategyVersion":version,
                    "entryChannel":channel,"closedCycles":0,
                    "wins":0,"realizedPnlUSDC":0.0,"commissionUSDC":0.0,"netBeforeFundingUSDC":0.0})
                item["closedCycles"] += 1
                item["wins"] += int(cycle["netBeforeFunding"] > 0)
                item["realizedPnlUSDC"] += cycle["realizedPnl"]
                item["commissionUSDC"] += cycle["commission"]
                item["netBeforeFundingUSDC"] += cycle["netBeforeFunding"]
                attributed.append(cycle["cycleId"])
        for item in by_channel.values():
            item["losses"] = item["closedCycles"] - item["wins"]
            item["winRatePct"] = round(item["wins"]/item["closedCycles"]*100,2)
            for field in ("realizedPnlUSDC","commissionUSDC","netBeforeFundingUSDC"):
                item[field] = round(item[field],8)
        return {
            "ok": True, "symbol": symbol, "source": "Binance USD-M userTrades + FUNDING_FEE income",
            "positionCycles": len(cycles), "closedCycles": len(closed),
            "openCycles": len(cycles)-len(closed), "wins": wins,
            "losses": len(accounted_closed)-wins,
            "accountedClosedCycles":len(accounted_closed),
            "winRatePct": round(wins/len(accounted_closed)*100, 2) if accounted_closed else None,
            "realizedPnlUSDC": round(realized, 8),
            "realizedPnlComplete": cycle_rebuild_complete,
            "commissionUSDC": round(commissions, 8),
            "netBeforeFundingUSDC": round(net, 8) if net_complete else None,
            "netAccountingComplete":net_complete,
            "cyclesWithUnconvertedCommission":len(cycles)-len(known_net_cycles),
            "cycleRebuildComplete":cycle_rebuild_complete,
            "anomalyCount":len(anomalies),
            "fundingUSDC": round(funding_total, 8),
            "netAfterFundingAccountLevelUSDC": round(net+funding_total, 8) if net_complete else None,
            "fundingAllocation": "UNALLOCATED_BY_POSITION_SIDE",
            "cycles": cycles[-100:], "anomalies": anomalies[-100:],
            "fillCount": len(fills), "fundingRecordCount": len(fund),
            "attributedClosedCycles":len(attributed),
            "unattributedClosedCycles":len(closed)-len(attributed),
            "byEntryChannel":by_channel,
            "coverageStartMs": int(meta.get(symbol+":coverage_start_ms", 0)) if meta else None,
            "lastSyncAtMs": int(meta.get(symbol+":last_sync_at", 0)) if meta else None,
            "realizedTradePnlIntegrated": True,
            "signalAttribution": "EXACT_ORDER_ID_LINK_FOR_NEW_ENTRIES; historical fills before rollout remain unlinked; mixed-channel cycles excluded from channel stats",
            "warning": ("仓位周期净值已按成交核算；资金费率仅做账户/品种级汇总，未分摊到LONG/SHORT周期。"
                        if net_complete else
                        "成交历史存在未换算手续费或无法完整重建的仓位成交（如历史窗口前开仓、孤立减仓、异常成交）；净盈亏暂不显示，避免误报。")
        }
