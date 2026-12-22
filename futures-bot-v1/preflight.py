"""Read-only Binance USD-M permission and position preflight.

NO real orders are submitted. Optional /order/test is a documented *test* endpoint
that does not reach the matching engine. Run only after any Retry-After expires.
No key values, balances or detailed positions are logged.

Paper trading is independent of the authenticated futures account: account positions,
Hedge Mode and existing algo orders must never disable a paper simulation. Live mode
supports Hedge Mode, but refuses to start over untracked existing positions/orders.
"""
import json
import os
import sys
from bot import API, SYMBOLS, seconds_until_binance_retry, BINANCE_RETRY_NOT_BEFORE_UTC
from wallet_view import parse_futures_wallet


def assess(api=None, allow_trade_test=False, mode=None):
    mode = str(mode or os.getenv("MODE", "paper")).lower()
    if mode not in ("paper", "live"):
        raise ValueError("MODE must be paper or live")
    remaining = seconds_until_binance_retry()
    result = {
        "kind": "binance_usdm_preflight_v2",
        "mode": mode,
        "outboundAllowed": remaining == 0,
        "retryNotBefore": BINANCE_RETRY_NOT_BEFORE_UTC or None,
        "retryRemainingSeconds": remaining,
        "keyPresent": bool(os.getenv("BINANCE_API_KEY")),
        "secretPresent": bool(os.getenv("BINANCE_API_SECRET")),
        "authenticated": False,
        "tradePermissionTested": False,
        "accountPositionCount": None,
        "hedgeMode": None,
        "protectiveOrderCount": None,
        "canEnableRealTrading": False,
        "blocker": None,
    }
    if remaining > 0:
        result["blocker"] = "exchange_cooldown"
        return result

    # A paper simulation needs public market data only. Missing private API
    # credentials are an account-view limitation, never a reason to disable it.
    if not (result["keyPresent"] and result["secretPresent"]):
        if mode == "paper":
            result["accountView"] = "credentials_not_configured"
            result["notice"] = "模拟交易独立运行，不需要币安实盘账户认证"
        else:
            result["blocker"] = "futures_credentials_not_present_on_this_service"
        return result

    client = api or API()
    try:
        client.server_time()
        balances = client.call("GET", "/fapi/v3/balance", signed=True)
        result["wallet"] = parse_futures_wallet(balances)
        positions = client.positions()
        hedge = client.call("GET", "/fapi/v1/positionSide/dual", signed=True)
        result["authenticated"] = True
        result["accountPositionCount"] = len(positions)
        result["hedgeMode"] = str(hedge.get("dualSidePosition", "")).lower() == "true"

        if mode == "paper":
            # These are real-account facts, not paper-engine blockers.
            result["accountView"] = "read_only"
            result["notice"] = "真实账户持仓/双向持仓/条件单不影响独立模拟交易"
            return result

        # The live engine explicitly supports Hedge Mode via positionSide LONG/SHORT.
        # Existing account positions remain blocked because the bot will not adopt them.
        if positions:
            result["blocker"] = "existing_account_positions"
            return result

        orders = []
        for symbol in SYMBOLS:
            orders.extend(client.algo_open(symbol))
        result["protectiveOrderCount"] = len(orders)
        if orders:
            result["blocker"] = "existing_algo_orders_manual_review"
            return result

        if allow_trade_test:
            # Test order requires TRADE permission but never enters matching engine.
            test_params = {
                "symbol": "BTCUSDT",
                "side": "BUY",
                "type": "MARKET",
                "quantity": "0.002",
            }
            if result["hedgeMode"]:
                test_params["positionSide"] = "LONG"
            client.call("POST", "/fapi/v1/order/test", test_params, signed=True)
            result["tradePermissionTested"] = True
        result["blocker"] = "durable_storage_and_live_recovery_not_certified"
    except Exception as e:
        # Do not print raw HTTP response bodies or private account details.
        msg = str(e)
        if any("HTTP " + str(code) in msg for code in (418, 429, 451)):
            result["blocker"] = "exchange_access_denied"
            result["httpError"] = next((x for x in (418, 429, 451) if f"HTTP {x}" in msg), None)
        else:
            result["blocker"] = "authenticated_preflight_failed"
            result["errorClass"] = type(e).__name__
    return result


if __name__ == "__main__":
    print(json.dumps(assess(allow_trade_test="--test-order" in sys.argv)))
