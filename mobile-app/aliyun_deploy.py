#!/usr/bin/env python3
"""Publish only the authenticated /app static bundle on the current Alibaba host.
No systemd unit is restarted and no trading process, ledger, or control file is touched.
"""
import base64
import os
import re
import sys
import time

REGION = "ap-southeast-1"
INSTANCE = "bc690db99d43448ea0aed4b55547aafc"
BRANCH = "hotfix/haipai-tp4130-production-20261212"

REMOTE = r"""#!/usr/bin/env bash
set -Eeuo pipefail
APP_SHA="__APP_SHA__"
APP_DIR=/opt/zl-mobile-app
CADDY=/etc/caddy/Caddyfile
test -d "$APP_DIR" || { echo MOBILE_AUTH_CHECK_FAILED_PATH=/app/; exit 31; }
test -f "$CADDY" || { echo MOBILE_AUTH_CHECK_FAILED_PATH=/app/; exit 32; }
grep -Fq 'handle_path /app/*' "$CADDY" || { echo MOBILE_AUTH_CHECK_FAILED_PATH=/app/; exit 33; }
grep -Fq 'root * /opt/zl-mobile-app' "$CADDY" || { echo MOBILE_AUTH_CHECK_FAILED_PATH=/app/; exit 34; }
# Keep the original EVENT10 routes untouched; ensure only the restored live futures API
# is routed through /futures/* to the real service on loopback port 10000.
python3 - "$CADDY" <<'PY'
from pathlib import Path
import os, re, shutil, sys, tempfile
path=Path(sys.argv[1])
source=path.read_text()
lines=source.splitlines()
starts=[i for i,line in enumerate(lines) if line.strip()=="handle_path /futures/* {"]
if len(starts)>1:
    raise SystemExit("MOBILE_FUTURES_PROXY_DUPLICATE_ABORT")
desired=[
    "  handle_path /futures/* {",
    "    reverse_proxy 127.0.0.1:10000",
    "  }",
]
changed=False
if starts:
    start=starts[0]
    end=None
    for i in range(start+1,len(lines)):
        if lines[i].strip()=="}":
            end=i
            break
    if end is None:
        raise SystemExit("MOBILE_FUTURES_PROXY_BLOCK_UNCLOSED")
    current=lines[start:end+1]
    if [x.strip() for x in current] != [x.strip() for x in desired]:
        # Replace only the /futures handler; every other site handler remains byte-for-byte.
        indent=lines[start][:len(lines[start])-len(lines[start].lstrip())]
        replacement=[indent+desired[0].strip(),indent+"  reverse_proxy 127.0.0.1:10000",indent+"}"]
        lines=lines[:start]+replacement+lines[end+1:]
        changed=True
else:
    app=next((i for i,line in enumerate(lines) if line.strip()=="handle_path /app/* {"),None)
    if app is None:
        raise SystemExit("MOBILE_APP_HANDLER_NOT_FOUND_FOR_FUTURES_PROXY")
    indent=lines[app][:len(lines[app])-len(lines[app].lstrip())]
    block=[indent+desired[0].strip(),indent+"  reverse_proxy 127.0.0.1:10000",indent+"}"]
    lines=lines[:app]+block+lines[app:]
    changed=True
if changed:
    backup=path.with_name("Caddyfile.pre-futures-proxy-repair")
    if not backup.exists():
        shutil.copy2(path,backup)
    fd,tmp=tempfile.mkstemp(prefix=".Caddyfile.futures.",dir=str(path.parent))
    try:
        with os.fdopen(fd,"w") as stream:
            stream.write("\n".join(lines)+"\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp,path.stat().st_mode & 0o777)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
print("MOBILE_FUTURES_PROXY_PRESENT=true")
print("MOBILE_FUTURES_PROXY_CHANGED="+str(changed).lower())
PY
if grep -Fq 'handle_path /futures/*' "$CADDY" && grep -A2 -F 'handle_path /futures/*' "$CADDY" | grep -Fq 'reverse_proxy 127.0.0.1:10000'; then
  if ! caddy validate --config "$CADDY"; then
    BACKUP_CADDY="$CADDY.pre-futures-proxy-repair"
    if [ -f "$BACKUP_CADDY" ]; then cp -a "$BACKUP_CADDY" "$CADDY"; fi
    exit 37
  fi
  systemctl reload caddy
  echo MOBILE_FUTURES_PROXY_TARGET=127.0.0.1:10000
else
  echo MOBILE_FUTURES_PROXY_VERIFY_FAILED
  exit 36
fi
BEFORE_FUTURES_PID="$(systemctl show -p MainPID --value zl-futures-bot-paper.service 2>/dev/null || true)"
test -n "$BEFORE_FUTURES_PID" && test "$BEFORE_FUTURES_PID" != "0" || { echo MOBILE_APP_TRADING_WORKER_NOT_ACTIVE; exit 35; }
STAGE="$(mktemp -d /tmp/zl-mobile-app-stage.XXXXXXXX)"
BACKUP="$(mktemp -d /opt/.zl-mobile-app-backup.XXXXXXXX)"
PUBLISHED=false
rollback() {
  code="$1"
  failed_command="$2"
  echo "MOBILE_APP_FAILURE_EXIT=$code"
  echo "MOBILE_APP_FAILURE_COMMAND=$failed_command"
  if [ "$PUBLISHED" = true ]; then
    cp -a "$BACKUP/." "$APP_DIR/"
    echo MOBILE_APP_ROLLED_BACK=true
  fi
  rm -rf "$STAGE"
  exit "$code"
}
trap 'code=$?; failed_command=$BASH_COMMAND; rollback "$code" "$failed_command"' ERR
for f in index.html app.js manifest.webmanifest sw.js icon.svg icon-192.png icon-512.png; do
  curl -fsSL --retry 3 --max-time 45 "https://raw.githubusercontent.com/zhoujunejune/ZL-Trading-Bot-Matrix/$APP_SHA/mobile-app/$f" -o "$STAGE/$f"
done
python3 - "$STAGE" "$APP_SHA" <<'PY'
from pathlib import Path
import json,re,sys,struct
root=Path(sys.argv[1]); sha=sys.argv[2]
assert re.fullmatch(r"[a-f0-9]{40}",sha)
js=root/"app.js"
source=js.read_text()
assert source.count("__ZL_APP_RELEASE_SHA__")==1
js.write_text(source.replace("__ZL_APP_RELEASE_SHA__",sha))
html=(root/"index.html").read_text()
js=js.read_text()
for marker in ('/app/app.js','/app/manifest.webmanifest','id="panel-futures"',
               'id="futuresLiveOn"','id="futuresLiveOff"'):
    assert marker in html,marker
assert "/futures/api/control" in js
manifest=json.loads((root/"manifest.webmanifest").read_text())
assert manifest.get("scope")=="/app/"
assert manifest.get("start_url")=="/app/#futures"
for size in (192,512):
    raw=(root/f"icon-{size}.png").read_bytes()
    assert raw[:8]==b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II",raw[16:24])==(size,size)
(root/"version.json").write_text(json.dumps(
    {"commit":sha,"updateType":"web","apkReinstallRequired":False},
    separators=(",",":")))
assert "__ZL_APP_RELEASE_SHA__" not in js
print("MOBILE_APP_STATIC_BUNDLE_VALID=true")
PY
cp -a "$APP_DIR/." "$BACKUP/"
PUBLISHED=true
for f in index.html app.js manifest.webmanifest sw.js icon.svg icon-192.png icon-512.png version.json; do
  install -o root -g root -m 0644 "$STAGE/$f" "$APP_DIR/.$f.new"
  mv -f "$APP_DIR/.$f.new" "$APP_DIR/$f"
done
test "$(systemctl show -p MainPID --value zl-futures-bot-paper.service)" = "$BEFORE_FUTURES_PID"
test -s "$APP_DIR/index.html" && test -s "$APP_DIR/app.js" && test -s "$APP_DIR/version.json"
python3 - "$APP_DIR/version.json" "$APP_SHA" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get("commit")==sys.argv[2]
assert d.get("updateType")=="web"
print("MOBILE_APP_RELEASE_SHA="+d["commit"])
PY
PUBLISHED=false
trap - ERR
rm -rf "$STAGE"
echo MOBILE_AUTH_CHECK_FAILED_PATH=none
echo MOBILE_APP_PWA_RELEASED=true
echo MOBILE_APP_ALL_TRADING_WORKERS_UNCHANGED=true
"""

def main():
    sha = os.getenv("GITHUB_SHA", "").lower()
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        print("MOBILE_APP_DEPLOY_ERROR: invalid commit SHA")
        return 10
    if os.getenv("GITHUB_REF_NAME") != BRANCH:
        print("MOBILE_APP_DEPLOY_ERROR: unexpected branch")
        return 11
    key = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID", "")
    secret = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "")
    if not key or not secret:
        print("MOBILE_APP_DEPLOY_ERROR: Alibaba credentials missing")
        return 12
    try:
        from alibabacloud_swas_open20200601.client import Client
        from alibabacloud_swas_open20200601 import models as m
        from alibabacloud_tea_openapi import models as om
        client = Client(om.Config(access_key_id=key, access_key_secret=secret,
            endpoint="swas.ap-southeast-1.aliyuncs.com", region_id=REGION))
        command = REMOTE.replace("__APP_SHA__", sha)
        response = client.run_command(m.RunCommandRequest(
            region_id=REGION, instance_id=INSTANCE,
            name="zl-mobile-app-static-release", type="RunShellScript",
            command_content=command, working_user="root", timeout=300))
        invoke_id = response.body.invoke_id
        if not invoke_id:
            print("MOBILE_APP_DEPLOY_ERROR: no Cloud Assistant invocation ID")
            return 13
        print("MOBILE_APP_TARGET_ID:", INSTANCE)
        print("MOBILE_APP_COMMIT:", sha)
        for _ in range(100):
            time.sleep(3)
            result = client.describe_invocation_result(m.DescribeInvocationResultRequest(
                region_id=REGION, instance_id=INSTANCE, invoke_id=invoke_id))
            inv = result.body.invocation_result
            if not inv:
                continue
            status = str(inv.invocation_status)
            if status not in ("Success", "Failed", "Aborted", "ExecutionTimeout",
                              "ExitCodeNonzero", "ClientNotRunning", "InstanceNotRunning"):
                continue
            raw = inv.output or ""
            try:
                if re.fullmatch(r"[A-Za-z0-9+/=\s]+", raw) and len(raw.strip()) % 4 == 0:
                    raw = base64.b64decode(raw, validate=True).decode("utf-8", "replace")
            except Exception:
                pass
            for line in raw.splitlines():
                if line.startswith(("MOBILE_", "MOBILE_APP_")):
                    print(line)
            if status != "Success" or int(inv.exit_code or 0) != 0:
                print("MOBILE_APP_DEPLOY_FAILED:", status, "EXIT", inv.exit_code)
                print(raw[-5000:])
                return 14
            if "MOBILE_APP_PWA_RELEASED=true" not in raw:
                print("MOBILE_APP_DEPLOY_UNCONFIRMED")
                print(raw[-5000:])
                return 15
            return 0
        print("MOBILE_APP_DEPLOY_UNCONFIRMED: Cloud Assistant result timeout")
        return 16
    except Exception as exc:
        print("MOBILE_APP_DEPLOY_API_ERROR:", type(exc).__name__)
        return 17

if __name__ == "__main__":
    sys.exit(main())
