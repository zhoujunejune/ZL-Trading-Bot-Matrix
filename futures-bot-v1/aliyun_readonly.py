#!/usr/bin/env python3
import os,sys,time,base64,re
REGION="ap-southeast-1"; INSTANCE="bc690db99d43448ea0aed4b55547aafc"; ENDPOINT="swas.ap-southeast-1.aliyuncs.com"
def main():
 k=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID",""); s=os.getenv("ALIBABA_CLOUD_ACCESS_KEY_SECRET","")
 if not k or not s: print("NO_CREDENTIALS"); return 2
 from alibabacloud_swas_open20200601.client import Client
 from alibabacloud_swas_open20200601 import models as m
 from alibabacloud_tea_openapi import models as om
 c=Client(om.Config(access_key_id=k,access_key_secret=s,endpoint=ENDPOINT,region_id=REGION))
 cmd=r'''#!/bin/bash
set +e
echo "--- UNIT ---"; systemctl cat zl-futures-bot-paper.service 2>/dev/null
echo "--- UNIT ENV NAMES ONLY ---"; systemctl show zl-futures-bot-paper.service -p EnvironmentFiles -p WorkingDirectory -p ExecStart --no-pager
echo "--- LISTEN ---"; ss -lntp
echo "--- NGINX ---"; nginx -T 2>/dev/null | grep -E 'server_name|proxy_pass|listen ' | head -100
echo "--- REPO ---"; cd /opt/zl-futures-bot/src 2>/dev/null || cd /opt/zl-futures-bot
pwd; git status --short --branch 2>/dev/null; git log -1 --oneline 2>/dev/null; git remote -v 2>/dev/null
echo "--- PROJECT FILES ---"; find /opt/zl-futures-bot -maxdepth 3 -type f \( -name 'serve.py' -o -name 'live_engine.py' -o -name 'live_dashboard.py' -o -name 'bot.py' -o -name '*control*.py' -o -name '*.service' \) -print 2>/dev/null | head -100
echo "--- HEALTH ROOT ---"; curl -skI --max-time 3 https://127.0.0.1/ 2>&1 | head -10
'''
 try:
  x=c.run_command(m.RunCommandRequest(region_id=REGION,instance_id=INSTANCE,name="zl-futures-production-inspection",type="RunShellScript",command_content=cmd,working_user="root",timeout=120))
  iid=x.body.invoke_id
  for _ in range(30):
   time.sleep(4); z=c.describe_invocation_result(m.DescribeInvocationResultRequest(region_id=REGION,instance_id=INSTANCE,invoke_id=iid)).body.invocation_result
   if z and str(z.invocation_status) in ("Success","Failed","Aborted","ExecutionTimeout","ExitCodeNonzero"):
    raw=z.output or ""
    try:
     if re.fullmatch(r"[A-Za-z0-9+/=\\s]+",raw) and len(raw.strip())%4==0: raw=base64.b64decode(raw,validate=True).decode("utf-8","replace")
    except: pass
    print("REMOTE_STATUS:",z.invocation_status,"EXIT:",z.exit_code); print(raw[-18000:]); return 0
  print("PENDING"); return 5
 except Exception as e: print(type(e).__name__,str(getattr(e,"code","unknown"))); return 6
if __name__=="__main__": sys.exit(main())
