"""Low-latency, read-only Binance USD-M market and multi-timeframe kline stream."""
import json
import threading
import time

import websocket

INTERVALS = ("1m", "5m", "15m", "1h", "4h")
KLINE_STALE_AFTER = {"1m": 8.0, "5m": 12.0, "15m": 20.0, "1h": 90.0, "4h": 300.0}
KLINE_LIMIT = 500
STREAM_NAMES = [
    "btcusdc@markPrice@1s",
    "btcusdc@aggTrade",
    *(f"btcusdc@kline_{interval}" for interval in INTERVALS),
]
BASE = "wss://fstream.binance.com/market/stream?streams=" + "/".join(STREAM_NAMES)
MARK_PRICE_URL = "wss://fstream.binance.com/market/ws/btcusdc@markPrice@1s"


class MarketStream:
    def __init__(self, url=BASE, stale_after=3.0):
        self.url = url
        self.stale_after = stale_after
        self.lock = threading.Lock()
        self.connected = False
        self.mark_connected = False
        self.started_at = None
        self.last_message_at = None
        self.mark_price = None
        self.mark_event_at = None
        self.last_trade_price = None
        self.last_trade_at = None
        self.buy_qty = 0.0
        self.sell_qty = 0.0
        self.trade_count = 0
        self.klines = {interval: [] for interval in INTERVALS}
        self.kline_ws_at = {interval: None for interval in INTERVALS}
        self.kline_final = {interval: None for interval in INTERVALS}
        self.kline_open_time = {interval: None for interval in INTERVALS}
        self.last_error = None
        self.app = None
        self.thread = None
        self.mark_app = None
        self.mark_thread = None
        self.stop_event = threading.Event()

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.started_at = int(time.time())
        self.stop_event.clear()
        # Keep mark price on the same routed combined market stream as aggTrade/klines.
        # This avoids a second socket appearing connected while never delivering mark events.
        self.thread = threading.Thread(target=self._run, name="binance-market-ws", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        for app in (self.app, self.mark_app):
            if app:
                try:
                    app.close()
                except Exception:
                    pass

    def _on_mark_open(self, ws):
        with self.lock:
            self.mark_connected = True

    def _on_mark_close(self, ws, code, reason):
        with self.lock:
            self.mark_connected = False

    def _on_mark_error(self, ws, error):
        with self.lock:
            self.mark_connected = False
            self.last_error = "markprice_" + type(error).__name__

    def _on_mark_message(self, ws, raw):
        try:
            packet = json.loads(raw)
            data = packet.get("data", packet) if isinstance(packet, dict) else packet
            if not isinstance(data, dict) or data.get("e") != "markPriceUpdate":
                return
            if str(data.get("s", "")).upper() != "BTCUSDC":
                return
            price = float(data["p"])
            event_at = int(data["E"])
            if price <= 0 or event_at <= 0:
                raise ValueError("invalid mark price")
            with self.lock:
                self.mark_price = price
                self.mark_event_at = event_at
                self.last_message_at = time.time()
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            with self.lock:
                self.last_error = "invalid_markprice_payload"

    def _run_mark(self):
        delay = 1
        while not self.stop_event.is_set():
            self.mark_app = websocket.WebSocketApp(
                MARK_PRICE_URL, on_open=self._on_mark_open, on_close=self._on_mark_close,
                on_error=self._on_mark_error, on_message=self._on_mark_message)
            try:
                self.mark_app.run_forever(ping_interval=20, ping_timeout=10, reconnect=0)
            except Exception as exc:
                with self.lock:
                    self.mark_connected = False
                    self.last_error = "markprice_" + type(exc).__name__
            if self.stop_event.wait(delay):
                break
            delay = min(delay * 2, 30)

    def _on_open(self, ws):
        with self.lock:
            self.connected = True
            self.last_error = None

    def _on_close(self, ws, code, reason):
        with self.lock:
            self.connected = False
            self.mark_connected = False

    def _on_error(self, ws, error):
        with self.lock:
            self.connected = False
            self.mark_connected = False
            self.last_error = type(error).__name__

    @staticmethod
    def _kline_row(kline):
        # Binance REST-compatible OHLCV row. The final slot is our WS finality flag;
        # strategy calculations use the first 7 fields and never require candle closure.
        return [
            int(kline["t"]), str(kline["o"]), str(kline["h"]), str(kline["l"]),
            str(kline["c"]), str(kline["v"]), int(kline["T"]),
            str(kline.get("q", "0")), int(kline.get("n", 0)),
            str(kline.get("V", "0")), str(kline.get("Q", "0")), bool(kline.get("x", False)),
        ]

    def seed_klines(self, interval, rows, before_monotonic=None):
        """Seed/repair historical candles from REST without overwriting a newer WS update."""
        if interval not in self.klines or not isinstance(rows, (list, tuple)):
            return
        normalized = [list(row) for row in rows if isinstance(row, (list, tuple)) and len(row) >= 7]
        if not normalized:
            return
        with self.lock:
            current = {int(row[0]): row for row in self.klines[interval]}
            if (before_monotonic is not None and self.kline_ws_at[interval] is not None
                    and self.kline_ws_at[interval] > before_monotonic):
                latest_open = self.kline_open_time[interval]
                if latest_open is not None and latest_open in current:
                    current[latest_open] = next(
                        row for row in self.klines[interval] if int(row[0]) == latest_open)
            for row in normalized:
                open_time = int(row[0])
                if open_time not in current:
                    current[open_time] = row
                elif not (before_monotonic is not None and self.kline_ws_at[interval] is not None
                          and self.kline_ws_at[interval] > before_monotonic
                          and open_time == self.kline_open_time[interval]):
                    current[open_time] = row
            self.klines[interval] = [current[key] for key in sorted(current)][-KLINE_LIMIT:]

    def get_klines(self, interval, limit=160):
        """Return current WS-maintained candles only while that interval is fresh."""
        if interval not in self.klines:
            return None
        with self.lock:
            received_at = self.kline_ws_at[interval]
            rows = self.klines[interval]
            max_age = KLINE_STALE_AFTER[interval]
            if (received_at is None or not rows or time.monotonic() - received_at > max_age):
                return None
            required_history={"1m":20,"5m":26,"15m":25,"1h":55,"4h":205}[interval]
            if len(rows) < min(limit, required_history):
                return None
            return [list(row) for row in rows[-limit:]]

    def _on_message(self, ws, raw):
        now = time.time()
        try:
            packet = json.loads(raw)
            data = packet.get("data", packet)
            event = data.get("e")
            with self.lock:
                self.last_message_at = now
                if event == "markPriceUpdate":
                    price = float(data["p"])
                    event_at = int(data.get("E", 0))
                    if price > 0 and event_at > 0 and str(data.get("s", "")).upper() == "BTCUSDC":
                        self.mark_price = price
                        self.mark_event_at = event_at
                        self.mark_connected = True
                elif event == "aggTrade":
                    price = float(data["p"])
                    qty = float(data["q"])
                    self.last_trade_price = price
                    self.last_trade_at = int(data.get("T", 0))
                    # m=true means the buyer was maker, i.e. aggressive seller.
                    if data.get("m", False):
                        self.sell_qty += qty
                    else:
                        self.buy_qty += qty
                    self.trade_count += 1
                elif event == "kline":
                    kline = data["k"]
                    interval = kline["i"]
                    if interval in self.klines and kline.get("s", "BTCUSDC") == "BTCUSDC":
                        row = self._kline_row(kline)
                        open_time = int(row[0])
                        rows = {int(item[0]): item for item in self.klines[interval]}
                        rows[open_time] = row
                        self.klines[interval] = [rows[key] for key in sorted(rows)][-KLINE_LIMIT:]
                        self.kline_ws_at[interval] = time.monotonic()
                        self.kline_open_time[interval] = open_time
                        self.kline_final[interval] = bool(kline.get("x", False))
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            with self.lock:
                self.last_error = "invalid_stream_payload"

    def _run(self):
        delay = 1
        while not self.stop_event.is_set():
            self.app = websocket.WebSocketApp(
                self.url, on_open=self._on_open, on_close=self._on_close,
                on_error=self._on_error, on_message=self._on_message)
            try:
                self.app.run_forever(ping_interval=20, ping_timeout=10, reconnect=0)
            except Exception as exc:
                with self.lock:
                    self.connected = False
                    self.last_error = type(exc).__name__
            if self.stop_event.wait(delay):
                break
            delay = min(delay * 2, 30)

    def latest_mark(self, max_age=None):
        with self.lock:
            if self.mark_price is None or self.mark_event_at is None:
                return None
            if time.time() - (self.mark_event_at / 1000.0) > (self.stale_after if max_age is None else max_age):
                return None
            return self.mark_price

    def snapshot(self):
        now = time.time()
        with self.lock:
            age = None if self.last_message_at is None else round(now - self.last_message_at, 3)
            mark_age = None if self.mark_event_at is None else max(0, int(now * 1000) - self.mark_event_at)
            trade_age = None if self.last_trade_at is None else max(0, int(now * 1000) - self.last_trade_at)
            kline_status = {}
            for interval in INTERVALS:
                received = self.kline_ws_at[interval]
                kline_status[interval] = {
                    "count": len(self.klines[interval]),
                    "ageMs": None if received is None else max(0, int((time.monotonic() - received) * 1000)),
                    "openTime": self.kline_open_time[interval],
                    "isFinal": self.kline_final[interval],
                    "fresh": bool(received is not None and time.monotonic() - received <= KLINE_STALE_AFTER[interval]),
                }
            return {
                "provider": "Binance USD-M WebSocket",
                "connected": self.connected and self.mark_connected,
                "marketStreamsConnected": self.connected,
                "markPriceStreamConnected": self.mark_connected,
                "fresh": bool(mark_age is not None and mark_age <= self.stale_after * 1000 and self.mark_price is not None),
                "messageAgeSeconds": age,
                "markPrice": self.mark_price,
                "markEventAgeMs": mark_age,
                "lastAggTradePrice": self.last_trade_price,
                "lastAggTradeAgeMs": trade_age,
                "aggressiveBuyQtySinceConnect": round(self.buy_qty, 8),
                "aggressiveSellQtySinceConnect": round(self.sell_qty, 8),
                "aggTradeCountSinceConnect": self.trade_count,
                "klines": kline_status,
                "lastError": self.last_error,
            }
