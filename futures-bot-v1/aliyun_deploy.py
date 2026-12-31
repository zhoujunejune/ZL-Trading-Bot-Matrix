#!/usr/bin/env python3
"""Deploy authenticated live-capable futures bot through Alibaba SWAS RunCommand.
Uses hardcoded target and audited command template; GH secrets never leave the
runner. Source is checked out at this workflow run's immutable commit SHA.
"""
# 2026-12-31: immutable-release deployment trigger; no trading behavior changed.
import base64
import os
import re
import sys
import time

REGION="ap-southeast-1"
INSTANCE="bc690db99d43448ea0aed4b55547aafc"
REPO="https://github.com/zhoujunejune/ZL-Trading-Bot-Matrix.git"
BRANCH="hotfix/haipai-tp4130-production-20261212"

def main():
    sha=os.getenv("GITHUB_SHA","").lower()
    if not re.fullmatch(r"[a-f0-9]{40}",sha):
        print("DEPLOY_ERROR: invalid commit SHA")
        return 10
    if os.getenv("GITHUB_REF_NAME")!=BRANCH:
        print("DEPLOY_ERROR: unexpected branch")
        return 11
    key=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID","")
    secret=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET","")
    if not key or not secret:
        print("DEPLOY_ERROR: GitHub secrets missing")
        return 12
    from alibabacloud_swas_open20200601.client import Client
    from alibabacloud_swas_open20200601 import models as m
    from alibabacloud_tea_openapi import models as om
    client=Client(om.Config(access_key_id=key,access_key_secret=secret,
        endpoint="swas.ap-southeast-1.aliyuncs.com",region_id=REGION))
    # Inspect live state before any restart; never force the owner switch off or flatten positions.
    cmd=f"""#!/bin/bash
set -Eeuo pipefail
ROOT=/opt/zl-futures-bot
RELEASE="$ROOT/releases/{sha}"
mkdir -p "$ROOT/releases"
# Deploy into an immutable release directory. Never reuse or overwrite the legacy src directory.
if [ -d "$RELEASE/.git" ]; then
  git -C "$RELEASE" fetch --depth=1 origin {BRANCH}
else
  if [ -e "$RELEASE" ]; then echo "DEPLOY_ABORT: release path exists but is not a git checkout"; exit 44; fi
  git clone --depth 1 --branch {BRANCH} {REPO} "$RELEASE"
fi
# The branch may advance while older workflow runs are queued; fetch the exact immutable commit.
git -C "$RELEASE" fetch --depth=1 origin {sha}
git -C "$RELEASE" checkout --force --detach {sha}
test "$(git -C "$RELEASE" rev-parse HEAD)" = "{sha}"
cd "$RELEASE"
python3 - <<'PY'
import json, os, shutil, tempfile
from pathlib import Path
ctl=Path('/var/lib/zl-futures-bot/live-control.json')
if ctl.exists() and json.loads(ctl.read_text()).get('enabled') is not False:
    raise SystemExit('DEPLOY_DEFERRED: live owner switch is not explicitly OFF')
paths=[Path('/var/lib/zl-futures-bot/live-state.json'),Path('/var/lib/zl-futures-bot/btcusdc-live-state.json')]
for p in paths:
    if p.exists():
        state=json.loads(p.read_text())
        if state.get('live_positions'):
            print('EXISTING_LIVE_POSITIONS_PRESERVED:',p.name,','.join(state.get('live_positions',{{}}).keys()))
p=Path('/var/lib/zl-futures-bot/btcusdc-live-state.json')
if p.exists():
    state=json.loads(p.read_text())
    if state.get('pending'):
        pending=state['pending']
        client_id=str(pending.get('clientId') or '')
        if not client_id or any(ch not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-' for ch in client_id):
            raise SystemExit('DEPLOY_ABORT: pending order client ID is invalid')
        backup=p.with_name(p.name+'.pre-startup-reconcile-'+client_id)
        if backup.exists():
            archived=json.loads(backup.read_text())
            if (archived.get('pending') or {{}}).get('clientId') != client_id:
                raise SystemExit('DEPLOY_ABORT: client-specific state backup mismatch')
        else:
            shutil.copy2(p,backup)
        print('PENDING_ORDER_SNAPSHOT_PRESERVED:',backup.name)
        print('PENDING_ORDER_PRESERVED_FOR_STARTUP_BINANCE_RECONCILIATION:',client_id)
print('DEPLOY_SAFE_RESTART_CHECK=PASS')
PY
bash futures-bot-v1/install_aliyun.sh
# A successful installer exit is not a release confirmation. Verify the exact immutable
# SHA actually used by systemd, and match the strategy constant exposed by the live API.
python3 - <<'PY'
import json, re, subprocess, time, urllib.request
from pathlib import Path
expected_commit = "{sha}"
expected_wd = "/opt/zl-futures-bot/releases/" + expected_commit
source = Path("futures-bot-v1/mtf_strategy.py").read_text()
strategy_prefix = 'STRATEGY_VERSION = "'
if strategy_prefix not in source:
    raise SystemExit("PRODUCTION_RELEASE_VERIFY_FAILED: strategy version constant missing")
expected_strategy = source.split(strategy_prefix, 1)[1].split('"', 1)[0]
if not expected_strategy:
    raise SystemExit("PRODUCTION_RELEASE_VERIFY_FAILED: empty strategy version")
last_error = None
deadline = time.monotonic() + 90
while time.monotonic() < deadline:
    try:
        active = subprocess.check_output(
            ["systemctl", "is-active", "zl-futures-bot-paper.service"], text=True
        ).strip()
        wd = subprocess.check_output(
            ["systemctl", "show", "zl-futures-bot-paper.service",
             "-p", "WorkingDirectory", "--value"], text=True
        ).strip()
        exec_start = subprocess.check_output(
            ["systemctl", "show", "zl-futures-bot-paper.service",
             "-p", "ExecStart", "--value"], text=True
        ).strip()
        if active != "active":
            raise RuntimeError("SYSTEMD_NOT_ACTIVE:" + active)
        if wd != expected_wd:
            raise RuntimeError("WORKING_DIRECTORY_MISMATCH:" + wd)
        actual_commit = subprocess.check_output(
            ["git", "-C", wd, "rev-parse", "HEAD"], text=True
        ).strip()
        if actual_commit != expected_commit:
            raise RuntimeError("RUNNING_SHA_MISMATCH:" + actual_commit)
        if "futures-bot-v1/serve.py" not in exec_start:
            raise RuntimeError("EXECSTART_MISMATCH:" + exec_start[:180])
        with urllib.request.urlopen("http://127.0.0.1:10000/status", timeout=5) as response:
            status = json.loads(response.read().decode("utf-8"))
        stream = status.get("marketStream") or dict()
        klines = stream.get("klines") or dict()
        if status.get("mode") != "live":
            raise RuntimeError("API_MODE_MISMATCH")
        if status.get("strategyVersion") != expected_strategy:
            raise RuntimeError("API_STRATEGY_VERSION_MISMATCH:" + str(status.get("strategyVersion")))
        if status.get("liveTradingEnabled") is not False:
            raise RuntimeError("LIVE_SWITCH_NOT_OFF")
        if status.get("workerRunning") is not True or status.get("workerError") not in (None, ""):
            raise RuntimeError("WORKER_NOT_HEALTHY")
        if not (stream.get("connected") is True and stream.get("fresh") is True
                and stream.get("markPriceStreamConnected") is True):
            raise RuntimeError("MARKET_STREAM_NOT_FRESH")
        if not all((klines.get(tf) or dict()).get("fresh") is True
                   for tf in ("5m", "15m", "1h", "4h")):
            raise RuntimeError("KLINE_STREAM_NOT_FRESH")
        # The signal audit lives beside the existing durable live ledger, not in
        # the UI/API response. Require fresh BUY and SELL rows before accepting release.
        audit_db = Path("/var/lib/zl-futures-bot/signal-audit.sqlite3")
        if not audit_db.is_file():
            raise RuntimeError("SIGNAL_AUDIT_DB_NOT_CREATED")
        import sqlite3, stat
        audit_mode = stat.S_IMODE(audit_db.stat().st_mode)
        if audit_mode & 0o077:
            raise RuntimeError("SIGNAL_AUDIT_DB_PERMISSIONS_NOT_PRIVATE:" + oct(audit_mode))
        with sqlite3.connect("file:" + str(audit_db) + "?mode=ro", uri=True, timeout=5) as audit_conn:
            integrity = audit_conn.execute("PRAGMA integrity_check").fetchone()[0]
            audit_count = audit_conn.execute(
                "SELECT COUNT(*) FROM signal_events WHERE strategy_version=?",
                (expected_strategy,)
            ).fetchone()[0]
            audit_sides = sorted(row[0] for row in audit_conn.execute(
                "SELECT DISTINCT side FROM signal_events WHERE strategy_version=?",
                (expected_strategy,)
            ).fetchall())
        if integrity != "ok":
            raise RuntimeError("SIGNAL_AUDIT_DB_INTEGRITY_FAILED:" + str(integrity))
        if audit_count < 2 or audit_sides != ["BUY", "SELL"]:
            raise RuntimeError("SIGNAL_AUDIT_DUAL_SIDE_ROWS_NOT_READY:" + str(audit_count) + ":" + str(audit_sides))
        print("SIGNAL_AUDIT_DB_VERIFIED=true")
        print("SIGNAL_AUDIT_EVENT_COUNT=" + str(audit_count))
        print("SIGNAL_AUDIT_DIRECTIONS=BUY,SELL")
        print("SIGNAL_AUDIT_DB_MODE=" + oct(audit_mode))
        print("PRODUCTION_RELEASE_SHA_VERIFIED=true")
        print("PRODUCTION_STRATEGY_VERSION_VERIFIED=" + expected_strategy)
        print("PRODUCTION_SERVICE_AND_API_VERIFIED=true")
        break
    except Exception as exc:
        last_error = type(exc).__name__ + ":" + str(exc)[:180]
        time.sleep(2)
else:
    raise SystemExit("PRODUCTION_RELEASE_VERIFY_FAILED:" + str(last_error))
PY
# Risk-lock recovery is deliberately excluded from deployment. Existing halt state is preserved.
# Read-only production market-stream diagnostic via the local status endpoint.
python3 - <<'PY'
import json, subprocess, time, urllib.request
url='http://127.0.0.1:10000/status'
last=None
payload=None
ready=False
for attempt in range(20):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            payload=json.loads(response.read().decode('utf-8'))
        stream=payload.get('marketStream') or {{}}
        klines=stream.get('klines') or {{}}
        ready=bool(stream.get('fresh') and all(
            (klines.get(tf) or {{}}).get('fresh')
            for tf in ('5m','15m','1h','4h')
        ))
        if ready:
            break
    except Exception as exc:
        last=type(exc).__name__
    time.sleep(2)
if payload is not None:
    stream=payload.get('marketStream') or {{}}
    print('PRODUCTION_MARKET_STREAM_DIAGNOSTIC:', json.dumps(dict(
        mode=payload.get('mode'),
        liveTradingEnabled=payload.get('liveTradingEnabled'),
        marketStream=stream
    ), ensure_ascii=False, sort_keys=True))
if not ready:
    print('PRODUCTION_MARKET_STREAM_NOT_FRESH_AFTER_WAIT:', last)
    subprocess.run(['journalctl','-u','zl-futures-bot-paper.service','-n','80','--no-pager'],check=False)
    raise SystemExit(9)
print('PRODUCTION_MARKET_STREAM_FRESH_ALL_PERIODS=true')
PY
"""
    try:
        print("DEPLOY_TARGET_ID:",INSTANCE)
        print("DEPLOY_COMMIT:",sha)
        print("DEPLOY_MODE: current Alibaba instance; preserve live switch, positions and pending orders")
        r=client.run_command(m.RunCommandRequest(region_id=REGION,instance_id=INSTANCE,
            name="zl-futures-v1-owner-live-install",type="RunShellScript",
            command_content=cmd,working_user="root",timeout=1000))
        invoke_id=r.body.invoke_id
        if not invoke_id:
            print("DEPLOY_ERROR: no invocation ID")
            return 13
        print("DEPLOY: Cloud Assistant accepted installation")
        for attempt in range(160):
            time.sleep(5)
            result=client.describe_invocation_result(m.DescribeInvocationResultRequest(
                region_id=REGION,instance_id=INSTANCE,invoke_id=invoke_id))
            inv=result.body.invocation_result
            if not inv:
                continue
            status=str(inv.invocation_status)
            if status in ("Success","Failed","Aborted","Invalid","ExecutionTimeout","ClientNotRunning",
                           "InstanceNotRunning","CommandNotApplicable","ExitCodeNonzero"):
                raw=inv.output or ""
                # SWAS SDK sometimes returns base64 text, despite docs describing plaintext.
                try:
                    if re.fullmatch(r"[A-Za-z0-9+/=\s]+",raw) and len(raw.strip())%4==0:
                        decoded=base64.b64decode(raw,validate=True).decode("utf-8","replace")
                        raw=decoded
                except Exception:
                    pass
                print("DEPLOY_STATUS:",status)
                print("DEPLOY_EXIT_CODE:",inv.exit_code)
                # Only static installer messages; no credentials are used on VM.
                print("DEPLOY_LOG_TAIL:",raw[-4500:])
                if status=="Success" and int(inv.exit_code)==42:
                    print("DEPLOY_RESULT: DEFERRED_SAFE; no live process or order was changed")
                    return 0
                return 0 if status=="Success" and int(inv.exit_code)==0 else 14
        print("DEPLOY_NOT_CONFIRMED: exceeded poll window; check Cloud Assistant results")
        return 15
    except Exception as e:
        # Never print opaque error messages containing request bodies or authorization.
        print("DEPLOY_API_ERROR_TYPE:",type(e).__name__)
        print("DEPLOY_API_ERROR_CODE:",str(getattr(e,"code","unknown"))[:70])
        return 16

if __name__=="__main__":
    sys.exit(main())
