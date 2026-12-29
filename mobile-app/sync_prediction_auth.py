#!/usr/bin/env python3
"""Sync only prediction-host Caddy Basic Auth with the existing GitHub secret."""
import base64, os, re, sys, time, shlex
from alibabacloud_swas_open20200601.client import Client
from alibabacloud_swas_open20200601 import models as sw
from alibabacloud_tea_openapi import models as api

REGION = "ap-southeast-1"
INSTANCE = "bc690db99d43448ea0aed4b55547aafc"
HOST = "prediction.47-237-135-203.sslip.io"

def main():
    password = os.environ.get("ZL_PANEL_PASSWORD", "")
    key = os.environ.get("ALIBABA_CLOUD_ACCESS_KEY_ID", "")
    secret = os.environ.get("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "")
    if not password or not key or not secret:
        print("AUTH_SYNC_MISSING_REQUIRED_SECRET")
        return 2
    try:
        import bcrypt
    except ImportError:
        print("AUTH_SYNC_BCRYPT_UNAVAILABLE")
        return 3
    new_hash = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")
    hash_b64 = base64.b64encode(new_hash.encode()).decode()
    remote = r"""#!/bin/sh
set -eu
CADDY=/etc/caddy/Caddyfile
BACKUP="/etc/caddy/Caddyfile.auth-backup.$(date -u +%Y%m%dT%H%M%SZ)"
cp -a "$CADDY" "$BACKUP"
export NEW_HASH_B64='__HASH_B64__'
python3 - <<'PY'
import os,base64,re,pathlib,sys
p=pathlib.Path("/etc/caddy/Caddyfile")
s=p.read_text()
host="prediction.47-237-135-203.sslip.io"
# Locate the exact host block and balance braces; never touch another site.
m=re.search(r"(?m)^"+re.escape(host)+r"\\s*\\{",s)
if not m: raise SystemExit("AUTH_SYNC_HOST_BLOCK_NOT_FOUND")
start=m.end()-1
depth=0; end=None
for i in range(start,len(s)):
    if s[i]=="{": depth+=1
    elif s[i]=="}":
        depth-=1
        if depth==0: end=i+1; break
if end is None: raise SystemExit("AUTH_SYNC_UNBALANCED_HOST_BLOCK")
block=s[start:end]
a=re.search(r"(?m)^\\s*basic_auth\\s*\\{",block)
if not a: raise SystemExit("AUTH_SYNC_BASIC_AUTH_NOT_FOUND")
bstart=a.end()-1; d=0; bend=None
for i in range(bstart,len(block)):
    if block[i]=="{": d+=1
    elif block[i]=="}":
        d-=1
        if d==0: bend=i+1; break
if bend is None: raise SystemExit("AUTH_SYNC_UNBALANCED_BASIC_AUTH")
auth=block[bstart:bend]
lines=auth.splitlines()
indices=[i for i,line in enumerate(lines) if re.match(r"^\\s*zl\\s+\\S+\\s*$",line)]
if len(indices)!=1: raise SystemExit("AUTH_SYNC_EXPECTED_EXACTLY_ONE_ZL_ENTRY")
new_hash=base64.b64decode(os.environ["NEW_HASH_B64"]).decode("ascii")
if not re.fullmatch(r"\\$2[aby]\\$[0-9]{2}\\$[./A-Za-z0-9]{53}",new_hash):
    raise SystemExit("AUTH_SYNC_GENERATED_HASH_INVALID")
i=indices[0]
indent=re.match(r"^\\s*",lines[i]).group(0)
lines[i]=indent+"zl "+new_hash
new_auth="\\n".join(lines)
new_block=block[:bstart]+new_auth+block[bend:]
p.write_text(s[:start]+new_block+s[end:])
print("AUTH_SYNC_TARGET_BLOCK_UPDATED=true")
PY
if ! caddy validate --config "$CADDY" --adapter caddyfile; then
  cp -a "$BACKUP" "$CADDY"
  echo AUTH_SYNC_VALIDATE_FAILED_ROLLED_BACK=true
  exit 21
fi
if ! systemctl reload caddy; then
  cp -a "$BACKUP" "$CADDY"
  caddy validate --config "$CADDY" --adapter caddyfile >/dev/null 2>&1 || true
  systemctl reload caddy || true
  echo AUTH_SYNC_RELOAD_FAILED_ROLLED_BACK=true
  exit 22
fi
echo AUTH_SYNC_CADDY_RELOAD_OK=true
echo AUTH_SYNC_BACKUP_CREATED=true
"""
    remote = remote.replace("__HASH_B64__", hash_b64)
    client = Client(api.Config(access_key_id=key, access_key_secret=secret,
        endpoint="swas.ap-southeast-1.aliyuncs.com", region_id=REGION))
    response = client.run_command(sw.RunCommandRequest(
        region_id=REGION, instance_id=INSTANCE, name="zl-prediction-basic-auth-sync",
        type="RunShellScript", command_content=remote, working_user="root", timeout=180))
    invoke_id = response.body.invoke_id
    if not invoke_id:
        print("AUTH_SYNC_NO_INVOCATION_ID"); return 4
    for _ in range(60):
        time.sleep(3)
        result = client.describe_invocation_result(sw.DescribeInvocationResultRequest(
            region_id=REGION, instance_id=INSTANCE, invoke_id=invoke_id))
        inv = result.body.invocation_result
        if not inv: continue
        status = str(inv.invocation_status)
        if status not in ("Success","Failed","Aborted","ExecutionTimeout","ExitCodeNonzero",
                          "ClientNotRunning","InstanceNotRunning"):
            continue
        raw = inv.output or ""
        try:
            if re.fullmatch(r"[A-Za-z0-9+/=\\s]+",raw) and len(raw.strip())%4==0:
                raw=base64.b64decode(raw,validate=True).decode("utf-8","replace")
        except Exception: pass
        for line in raw.splitlines():
            if line.startswith("AUTH_SYNC_"): print(line)
        if status!="Success" or int(inv.exit_code or 0)!=0:
            print("AUTH_SYNC_REMOTE_FAILED",status,"EXIT",inv.exit_code)
            return 5
        if "AUTH_SYNC_CADDY_RELOAD_OK=true" not in raw:
            print("AUTH_SYNC_NOT_CONFIRMED"); return 6
        return 0
    print("AUTH_SYNC_REMOTE_TIMEOUT"); return 7

if __name__=="__main__":
    sys.exit(main())
