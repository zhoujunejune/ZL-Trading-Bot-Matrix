"""Local-only Binance futures paper dashboard behind an authenticated HTTPS proxy."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import datetime as dt
import html
import json
import os
import pathlib
import threading
import time
import traceback

import bot
from controls import read_control, change
from dashboard import PAGE
from live_dashboard import PAGE as LIVE_PAGE
import live_control
import live_settings
import live_engine
from ai_trading_memory import TradingMemory, backup_sqlite_database
from binance_trade_reconciliation import BinanceTradeReconciler
from market_health import snapshot as market_snapshot
from position_view import view as paper_position_view
from paper_portfolio import positions_for_display, reserved_margin
import quotes
from preflight import assess
from wallet_view import parse_futures_wallet, public_wallet

BOOT_AT=dt.datetime.now(dt.timezone.utc).isoformat()
WORKER={"running":False,"error":None,"finished_at":None,"preflight":None,"wallet":None}
LIVE_WORKER={"running":False,"error":None,"finished_at":None}
AI_MEMORY_WORKER={"running":False,"error":None,"lastCycleAt":None,"lastResult":None,"tradeReconciliation":None,"backup":None}
QUOTE_STOP=threading.Event()

def live_worker():
    LIVE_WORKER["running"]=True
    try:
        if os.getenv("ENABLE_LIVE_ENGINE","false").lower()!="true":
            raise RuntimeError("Live engine is not enabled on this server")
        live_control.disarm_at_startup()
        live_engine.main()
    except Exception as e:
        LIVE_WORKER["error"]=str(e)[:180]
        LIVE_WORKER["finished_at"]=dt.datetime.now(dt.timezone.utc).isoformat()
        bot.log("live_worker_failed",errorClass=type(e).__name__)
    finally:
        LIVE_WORKER["running"]=False

def ai_memory_worker():
    """Research-only memory sync and DeepSeek shadow analysis; never touches orders."""
    AI_MEMORY_WORKER["running"]=True
    try:
        memory=TradingMemory()
        reconciler=BinanceTradeReconciler()
        last_reconciliation=-300.0
        last_backup=0.0
        while not QUOTE_STOP.is_set():
            try:
                # Local-only SQLite online backups; no trading records or secrets
                # are uploaded. Backup failures never block the live trading worker.
                if time.monotonic()-last_backup>=24*60*60:
                    try:
                        memory_backup=backup_sqlite_database(memory.db_path)
                        recon_backup=backup_sqlite_database(reconciler.db_path)
                        AI_MEMORY_WORKER["backup"]={
                            "ok":bool(memory_backup.get("ok") and recon_backup.get("ok")),
                            "memory":pathlib.Path(memory_backup.get("path","")).name if memory_backup.get("ok") else memory_backup.get("reason"),
                            "reconciliation":pathlib.Path(recon_backup.get("path","")).name if recon_backup.get("ok") else recon_backup.get("reason"),
                            "at":dt.datetime.now(dt.timezone.utc).isoformat(),
                            "scope":"LOCAL_ONLY_LAST_7_DAILY_COPIES",
                        }
                    except Exception as backup_exc:
                        AI_MEMORY_WORKER["backup"]={
                            "ok":False,"errorClass":type(backup_exc).__name__,
                            "at":dt.datetime.now(dt.timezone.utc).isoformat(),
                            "scope":"LOCAL_ONLY_LAST_7_DAILY_COPIES",
                        }
                    last_backup=time.monotonic()
                    if not (AI_MEMORY_WORKER.get("backup") or {}).get("ok"):
                        # Retry a failed local backup after five minutes, not every poll.
                        last_backup-=24*60*60-300
                market=live_engine.market_stream_status()
                scan={
                    "strategyVersion":live_engine.STRATEGY_VERSION,
                    "lastScan":(live_engine.load().get("last_scan") or {}),
                }
                # Refresh real exchange PnL before analyzing a fresh signal so the
                # first shadow decision after startup can use existing trade history.
                # This is read-only and rate-limited to one sync every five minutes.
                if (os.getenv("BINANCE_API_KEY") and os.getenv("BINANCE_API_SECRET")
                        and time.monotonic()-last_reconciliation>=300):
                    try:
                        recon_result=reconciler.sync(bot.API(),symbol="BTCUSDC")
                        AI_MEMORY_WORKER["tradeReconciliation"]={
                            **reconciler.summary("BTCUSDC"),"lastSync":recon_result}
                        last_reconciliation=time.monotonic()
                    except Exception as recon_exc:
                        AI_MEMORY_WORKER["tradeReconciliationError"]=(
                            type(recon_exc).__name__+":"+str(recon_exc)[:140])
                        # Retry after five minutes; do not hammer Binance on failures.
                        last_reconciliation=time.monotonic()
                result=memory.process_once(market_context=market,scan_context=scan)
                AI_MEMORY_WORKER.update({
                    "lastCycleAt":dt.datetime.now(dt.timezone.utc).isoformat(),
                    "lastResult":result,"error":None,
                })
            except Exception as exc:
                AI_MEMORY_WORKER["error"]=type(exc).__name__+":"+str(exc)[:140]
                bot.log("ai_memory_cycle_failed",errorClass=type(exc).__name__)
            if QUOTE_STOP.wait(30):
                break
    except Exception as exc:
        AI_MEMORY_WORKER["error"]=type(exc).__name__+":"+str(exc)[:140]
        bot.log("ai_memory_worker_failed",errorClass=type(exc).__name__)
    finally:
        AI_MEMORY_WORKER["running"]=False


def refresh_wallet():
    """Read-only Binance account wallet refresh (120s), independent of paper PnL.

    Never places orders. Stops further polling on Binance 418/429/451.
    """
    while not QUOTE_STOP.wait(120):
        try:
            api=bot.API()
            api.server_time()
            fresh=parse_futures_wallet(api.call("GET","/fapi/v3/balance",signed=True))
            WORKER["wallet"]=fresh
        except Exception as e:
            msg=str(e)
            status="exchange_restricted" if any("HTTP "+str(code) in msg for code in (418,429,451)) else "refresh_failed"
            prev=WORKER.get("wallet") or {"assets":{},"asOf":None}
            WORKER["wallet"]={**prev,"status":status}
            if status=="exchange_restricted":
                return


def worker():
    WORKER["running"]=True
    try:
        if bot.MODE=="live":
            live_control.disarm_at_startup()  # A restart must never auto-enable real money orders.
            # Clear only stale global latches created by transient cycle exceptions
            # before preflight performs any Binance network request.
            live_engine.clear_legacy_transient_cycle_halt()
        # No outbound requests during Binance 418 cooldown. After expiry, allow a
        # one-off test order permission check (does not enter matching engine).
        check=assess(allow_trade_test=bot.MODE in ("paper","live"))
        WORKER["wallet"]=check.get("wallet")
        WORKER["preflight"]={
            "outboundAllowed":check.get("outboundAllowed",False),
            "credentialNamesPresent":check.get("keyPresent",False) and check.get("secretPresent",False),
            "authenticated":check.get("authenticated",False),
            "testOrderPermission":check.get("tradePermissionTested",False),
            "durableStorageCertified":check.get("durableStorageCertified",False),
            "recoverySelfTestPassed":check.get("recoverySelfTestPassed",False),
            "canEnableRealTrading":check.get("canEnableRealTrading",False),
            "blocker":check.get("blocker"),
        }
        if not check.get("outboundAllowed"):
            raise RuntimeError("Exchange ban/cooldown until "+str(check.get("retryNotBefore")))
        # One aggregated public mark-price request every 15s; no trade keys used.
        # Failure with 418/429/451 stops this collector, not an IP bypass/retry.
        threading.Thread(target=quotes.run_quotes,args=(lambda:WORKER["running"],QUOTE_STOP),
                         name="paper-market-prices",daemon=True).start()
        if check.get("authenticated") and check.get("wallet"):
            threading.Thread(target=refresh_wallet,
                             name="readonly-futures-wallet",daemon=True).start()
        if bot.MODE=="live":
            # MODE=live owns the single live engine in this process. Keep the
            # status flag aligned with the actual engine lifecycle; the owner
            # switch remains OFF until the dashboard explicitly arms it.
            LIVE_WORKER["running"]=True
            try:
                live_engine.main()
            finally:
                LIVE_WORKER["running"]=False
        else:
            if os.getenv("ENABLE_LIVE_ENGINE","false").lower()=="true":
                threading.Thread(target=live_worker,name="btc-usdc-live-engine",daemon=True).start()
            bot.main()
    except Exception as e:
        WORKER["error"]=str(e)[:200]
        WORKER["finished_at"]=dt.datetime.now(dt.timezone.utc).isoformat()
        bot.log("worker_failed", error=str(e)[:200])
    finally:
        WORKER["running"]=False
        QUOTE_STOP.set()

def public_snapshot():
    if bot.MODE=="live":
        try:
            return live_engine.snapshot(WORKER,quotes.current())
        except Exception as e:
            return {"mode":"live","liveTradingEnabled":False,"workerRunning":WORKER["running"],
                    "error":"live_state_unavailable","halted":True}
    try:
        current=bot.load()
        trades=current.get("history") or []
        balance=float(current.get("balance",bot.PAPER_BALANCE))
        days=[round(float(t.get("net",0)),6) for t in trades]
        stats={symbol:{"closed":0,"wins":0,"net":0.0,"open":False}
               for symbol in bot.SYMBOLS}
        for t in trades:
            symbol=(t.get("trade") or {}).get("symbol")
            if symbol in stats:
                st=stats[symbol]
                net=float(t.get("net",0))
                st["closed"]+=1
                st["wins"]+=int(net>0)
                st["net"]+=net
        paper_positions=positions_for_display(current)
        for symbol in paper_positions:
            if symbol in stats:
                stats[symbol]["open"]=True
        for st in stats.values():
            st["net"]=round(st["net"],4)
        market=market_snapshot(WORKER["running"])
        latest_prices=quotes.current()
        positions=list(paper_positions.values())
        position_details=[paper_position_view(trade,latest_prices,bot.TAKER_FEE) for trade in positions]
        position_details=[p for p in position_details if p is not None]
        simulation_reserved_by_asset={"USDT":0.0,"USDC":0.0}
        for trade in positions:
            asset="USDC" if trade["symbol"]=="BTCUSDC" else "USDT"
            simulation_reserved_by_asset[asset]+=reserved_margin({trade["symbol"]:trade},read_control()["leverage"])
        for asset in simulation_reserved_by_asset:
            simulation_reserved_by_asset[asset]=round(simulation_reserved_by_asset[asset],4)
        total_reserved=sum(simulation_reserved_by_asset.values())
        usdc_realized=round(sum(float(t.get("net",0)) for t in trades
                               if (t.get("trade") or {}).get("symbol")=="BTCUSDC"),4)
        # A worker thread is not by itself evidence of fresh Binance prices.
        if WORKER["error"] and any(x in WORKER["error"] for x in ("418","429","451")):
            market["status"]="exchange_restricted"
        return {
            "app":"zl-futures-bot-v1",
            "mode":"paper",
            "liveTradingEnabled":False,
            "storageNote":("Local state file: "+str(bot.STATE_FILE)+". On a persistent server disk, it survives service restarts; disk replacement or deletion loses data; no backup configured." if bot.STATE_FILE.is_absolute() else "Relative local state on ephemeral hosting may disappear after redeploy or restart; not a durable performance record."),
            "strategy":"BTCUSDC 用户策略：30m EMA50/200 + 15m近5根支撑阻力 + 5m回踩/突破回踩 + 1m确认",
            "configuredSymbols":bot.SYMBOLS,
            "supportedSymbols":list(quotes.SYMBOLS),
            "paperCurrencyNote":"Single synthetic U wallet; USDT and USDC accounted 1:1 (not actual exchange balances).",
            "startingBalance":bot.PAPER_BALANCE,
            "simulatedBalance":round(balance,4),
            "simulatedPnL":round(balance-bot.PAPER_BALANCE,4),
            "closedTrades":len(trades),
            "strategyVersion":"BTCUSDC_USER_STRATEGY_V1",
            "consecutiveLosses":int(current.get("consecutive_losses",0)),
            
            "consecutiveLossLimit":2,
            "wins":sum(1 for x in days if x>0),
            "losses":sum(1 for x in days if x<=0),
            "symbolStats":stats,
            "onePositionAcrossAllSymbols":False,
            "onePositionPerSymbol":True,
            "cooldownRemainingSeconds":0,
            "maxConcurrentPaperPositions":len(bot.SYMBOLS),
            "paperReservedMargin":round(total_reserved,4),
            "paperMarginByAsset":simulation_reserved_by_asset,
            "paperFreeMargin":round(max(0.,balance-total_reserved),4),
            "paperUSDCRealizedPnL":usdc_realized,
            "futuresWallet":public_wallet(WORKER.get("wallet")),
            "lastTrades":[{"symbol":str((t.get("trade") or {}).get("symbol","UNKNOWN")),
                           "side":str((t.get("trade") or {}).get("side","")),
                           "net":round(float(t.get("net",0)),4),
                           "reason":str(t.get("reason",""))[:30],
                           "at":t.get("at"),
                           "marginAsset":"USDC" if (t.get("trade") or {}).get("symbol")=="BTCUSDC" else "USDT"} for t in trades[-12:]],
            "position":positions[0] if positions else None,  # old API consumer compatibility
            "positionDetail":position_details[0] if position_details else None,
            "positions":positions,
            "positionDetails":position_details,
            "latestPrices":latest_prices,
            "halted":bool(current.get("halt",False)),
            "workerRunning":WORKER["running"],
            "workerError":WORKER["error"],
            "preflight":WORKER["preflight"],
            "control":read_control(),
            "liveSizing":live_settings.read(),
            "marketHealth":market,
            "exchangeAccess":market["status"],
            "leverageConfigured":bot.LEVERAGE,
            "leverageMaximum":30,
            "riskPerTradePercent":25.0,
            "liveEngineAvailable":os.getenv("ENABLE_LIVE_ENGINE","false").lower()=="true",
            "liveTradingEnabled":live_control.read()["enabled"],
            "liveWorkerRunning":LIVE_WORKER["running"],
            "liveWorkerError":LIVE_WORKER["error"],
            "liveControl":live_control.read(),
            "liveHalted":(live_engine.load().get("halt",True) if os.getenv("ENABLE_LIVE_ENGINE","false").lower()=="true" else True),
            "livePositions":(list(live_engine.load().get("live_positions",{}).values()) if os.getenv("ENABLE_LIVE_ENGINE","false").lower()=="true" else []),
            "liveSignal":(live_engine.load().get("last_scan",{}) if os.getenv("ENABLE_LIVE_ENGINE","false").lower()=="true" else {}),
            "marketStream":(live_engine.market_stream_status() if os.getenv("ENABLE_LIVE_ENGINE","false").lower()=="true" else {"connected":False,"fresh":False,"reason":"live_engine_disabled"}),
            "instanceBootAt":BOOT_AT,
            "serverNow":dt.datetime.now(dt.timezone.utc).isoformat(),
            "note":"Paper trades use reference mark prices, estimated fees, no order-book fill/slippage. Not proof of profit.",
        }
    except Exception as e:
        return {"app":"zl-futures-bot-v1","mode":"paper","liveTradingEnabled":False,"error":"state_unavailable", "workerRunning":WORKER["running"]}

class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        # This endpoint must NEVER be accessible without the HTTPS reverse-proxy login.
        # Without a configured origin all writes are disabled, including localhost calls.
        import urllib.parse
        origin=os.environ.get("PUBLIC_ORIGIN","")
        if bot.MODE not in ("paper","live") or not origin or not origin.startswith("https://"):
            self.send_json({"error":"remote controls are not configured"},503);return
        expected_host=urllib.parse.urlsplit(origin).netloc
        if (self.path!="/api/control" or self.headers.get("Origin","")!=origin
            or self.headers.get("Host","")!=expected_host
            or self.headers.get("X-ZL-Control","")!="v1"
            or self.headers.get("Content-Type","").split(";")[0]!="application/json"
            or self.headers.get("Sec-Fetch-Site","same-origin") not in ("same-origin","none")):
            self.send_json({"error":"unauthorized action or origin"},403);return
        try:
            size=int(self.headers.get("Content-Length","0"))
            if size<=0 or size>512:
                self.send_json({"error":"invalid request size"},413);return
            obj=json.loads(self.rfile.read(size).decode("utf-8"))
            if not isinstance(obj,dict) or set(obj)-{"action","payload"}:
                raise ValueError("invalid command")
            action=obj.get("action")
            if not isinstance(action,str):raise ValueError("action must be a string")
            if bot.MODE=="live" and action in ("live_off","live_on"):
                if action=="live_off":
                    result=live_control.save_enabled(False)
                else:
                    if not LIVE_WORKER["running"] or LIVE_WORKER["error"]:
                        raise ValueError("实盘引擎尚未正常运行")
                    if bot.KILL_FILE.exists():
                        raise ValueError("存在紧急锁定文件，禁止实盘开启")
                    state=live_engine.load()
                    if state.get("halt") or state.get("pending"):
                        raise ValueError("实盘流水存在未确认或锁定状态，禁止开启")
                    params=read_control()
                    if params["emergency_stop"] or not params["entry_enabled"]:
                        raise ValueError("交易控制仍是暂停或紧急锁定状态")
                    if params["leverage"]!=30 or params["risk_fraction"]!=0.25 or params["max_margin_fraction"]!=1.0:
                        raise ValueError("实盘风控参数与已确认配置不一致")
                    readiness=assess(allow_trade_test=True)
                    if not readiness.get("canEnableRealTrading"):
                        raise ValueError("实盘验收未通过："+str(readiness.get("blocker","unknown")))
                    # Publish this explicit owner-triggered permission test result;
                    # startup preflight intentionally skips /order/test.
                    WORKER["preflight"]={
                        "outboundAllowed":readiness.get("outboundAllowed",False),
                        "credentialNamesPresent":readiness.get("keyPresent",False) and readiness.get("secretPresent",False),
                        "authenticated":readiness.get("authenticated",False),
                        "testOrderPermission":readiness.get("tradePermissionTested",False),
                        "durableStorageCertified":readiness.get("durableStorageCertified",False),
                        "recoverySelfTestPassed":readiness.get("recoverySelfTestPassed",False),
                        "canEnableRealTrading":readiness.get("canEnableRealTrading",False),
                        "blocker":readiness.get("blocker"),
                    }
                    if not live_engine.STATE_FILE.exists():
                        live_engine.persist(live_engine.blank())
                    if not live_engine.STATE_FILE.exists():
                        live_engine.persist(live_engine.blank())
                    result=live_control.save_enabled(True)
            elif bot.MODE=="live":
                if action=="set_margin":
                    # Set only the user-entered per-entry USDC margin.
                    # Leverage remains the existing server-side setting.
                    result=live_settings.save_margin(obj.get("payload"))
                else:
                    raise ValueError("实盘页面只支持开关和设置每笔投入保证金")
            else:
                result=change(action,obj.get("payload"))
            self.send_json({"ok":True,"control":result})
        except (ValueError,TypeError,json.JSONDecodeError) as e:
            self.send_json({"error":str(e)[:160]},400)
        except Exception:
            self.send_json({"error":"control update failed"},500)
    def do_GET(self):
        # Mobile browsers and password managers may append query strings or use
        # /index.html after completing their HTTP Basic-Auth prompt.
        # Parse only the path; never log query strings or credentials.
        from urllib.parse import urlsplit
        path=urlsplit(self.path).path
        if path in ("/healthz","/health"):
            payload={"ok":True,"mode":bot.MODE,"workerRunning":WORKER["running"],"bootAt":BOOT_AT}
            self.send_json(payload)
        elif path=="/status":
            self.send_json(public_snapshot())
        elif path=="/api/ai-memory":
            try:
                payload=TradingMemory().summary(strategy_version=live_engine.STRATEGY_VERSION)
                payload["tradeReconciliation"]=BinanceTradeReconciler().summary("BTCUSDC")
                payload["worker"]={**AI_MEMORY_WORKER}
                self.send_json(payload)
            except Exception as exc:
                self.send_json({"ok":False,"error":"ai_memory_unavailable",
                                "errorClass":type(exc).__name__},503)
        elif path in ("/","/index.html","/dashboard","/dashboard/"):
            payload=(LIVE_PAGE if bot.MODE=="live" else PAGE).encode()
            self.send_response(200)
            self.send_header("Content-Type","text/html; charset=utf-8")
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self.send_error(404)
    def send_json(self,value,status=200):
        payload=json.dumps(value,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
    def log_message(self,format,*args):
        pass

def main():
    if bot.MODE not in ("paper","live"):
        raise RuntimeError("Invalid futures engine mode")
    t=threading.Thread(target=worker,name="futures-engine",daemon=True)
    t.start()
    if bot.MODE=="live" and os.getenv("ENABLE_LIVE_ENGINE","false").lower()=="true":
        threading.Thread(target=ai_memory_worker,name="ai-trading-memory",daemon=True).start()
    port=int(os.environ.get("PORT","10000"))
    bot.log("paper_control_http_ready",port=port,boundHost=os.environ.get("BIND_HOST", "127.0.0.1"))
    ThreadingHTTPServer((os.environ.get("BIND_HOST", "127.0.0.1"),port),Handler).serve_forever()

if __name__=="__main__":
    main()
