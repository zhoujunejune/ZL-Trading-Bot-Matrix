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
test -d "$APP_DIR" || { echo EVENT10_AI_APP_DIRECTORY_MISSING; exit 31; }
test -f "$APP_DIR/index.html" && test -f "$APP_DIR/app.js" || { echo EVENT10_AI_APP_CURRENT_ASSETS_MISSING; exit 32; }
STAGE="$(mktemp -d /tmp/zl-event10-ai-app-stage.XXXXXXXX)"
BACKUP="$(mktemp -d /tmp/zl-event10-ai-app-backup.XXXXXXXX)"
cleanup(){ rm -rf "$STAGE" "$BACKUP"; }
rollback(){
  code="$1"
  trap - ERR
  for f in index.html app.js version.json; do
    if [ -f "$BACKUP/$f" ]; then
      cp -a "$BACKUP/$f" "$APP_DIR/.$f.restore"
      mv -f "$APP_DIR/.$f.restore" "$APP_DIR/$f"
    fi
  done
  cleanup
  echo EVENT10_AI_APP_ROLLED_BACK=true
  exit "$code"
}
trap 'code=$?; rollback "$code"' ERR
for f in index.html app.js; do
  curl -fsSL --retry 3 --max-time 45 "https://raw.githubusercontent.com/zhoujunejune/ZL-Trading-Bot-Matrix/$APP_SHA/mobile-app/$f" -o "$STAGE/$f"
done
python3 - "$STAGE" "$APP_SHA" <<'PY'
from pathlib import Path
import json,re,sys
root=Path(sys.argv[1]); sha=sys.argv[2]
assert re.fullmatch(r"[a-f0-9]{40}",sha)
html=(root/"index.html").read_text()
js=(root/"app.js").read_text()
for marker in ('id="eventAiBrainCard"','id="eAiBrainDirection"','id="eAiBrainConfidence"','id="eAiBrainAccuracy"'):
    assert marker in html,marker
for marker in ('const ai=e.aiBrain||{}','eAiBrainDirection','eAiBrainConfidence','eAiBrainEvidence','/event10/api/status'):
    assert marker in js,marker
assert "__ZL_APP_RELEASE_SHA__" in js
js=js.replace("__ZL_APP_RELEASE_SHA__",sha)
(root/"app.js").write_text(js)
(root/"version.json").write_text(json.dumps(
    {"commit":sha,"updateType":"web","apkReinstallRequired":False},
    separators=(",",":")))
assert "__ZL_APP_RELEASE_SHA__" not in js
print("EVENT10_AI_APP_BUNDLE_VALID=true")
PY
for f in index.html app.js version.json; do
  if [ -f "$APP_DIR/$f" ]; then cp -a "$APP_DIR/$f" "$BACKUP/$f"; fi
done
for f in index.html app.js version.json; do
  install -o root -g root -m 0644 "$STAGE/$f" "$APP_DIR/.$f.new"
  mv -f "$APP_DIR/.$f.new" "$APP_DIR/$f"
done
python3 - "$APP_DIR" "$APP_SHA" <<'PY'
from pathlib import Path
import json,sys
root=Path(sys.argv[1]); sha=sys.argv[2]
html=(root/"index.html").read_text(); js=(root/"app.js").read_text()
assert 'id="eventAiBrainCard"' in html
assert 'id="eAiBrainDirection"' in html
assert 'const ai=e.aiBrain||{}' in js
assert json.loads((root/"version.json").read_text())["commit"]==sha
print("EVENT10_AI_APP_RELEASE_SHA="+sha)
PY
trap - ERR
cleanup
echo EVENT10_AI_APP_FILES_PUBLISHED=true
echo MOBILE_APP_ONLY_STATIC_FILES_UPDATED=true
echo MOBILE_APP_PWA_RELEASED=true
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
