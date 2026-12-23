#!/usr/bin/env bash
set -Eeuo pipefail
exec 2>&1
test "$(id -u)" -eq 0
[[ "${APP_SHA:-}" =~ ^[0-9a-f]{40}$ ]]
[[ "${#PANEL_HASH}" -eq 60 ]] || { echo EVENT10_PANEL_HASH_LENGTH_INVALID; exit 2; }
HOST="prediction.47-237-135-203.sslip.io"
STAGE="$(mktemp -d /tmp/zl-event10-fresh.XXXXXXXX)"
echo EVENT10_PRECHECKS_OK=true
echo EVENT10_TARGET_HOST="$HOST"
echo EVENT10_SOURCE_SHA="$APP_SHA"

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get -o DPkg::Lock::Timeout=300 install -y ca-certificates curl gnupg python3 xz-utils
echo EVENT10_BASE_PACKAGES_READY=true

# Install Node.js 22 LTS using the official NodeSource setup package.
echo EVENT10_NODE_SOURCE_SETUP_BEGIN=true
curl -fsSL --retry 3 --max-time 60 https://deb.nodesource.com/setup_22.x | bash -
echo EVENT10_NODE_SOURCE_SETUP_OK=true
apt-get -o DPkg::Lock::Timeout=300 install -y nodejs
echo EVENT10_NODE_PACKAGE_INSTALLED=true
node --version | grep -E '^v22[.]'
echo EVENT10_NODE_VERSION_OK=true

# Install Caddy for HTTPS and Basic Auth.
install -d -m 0755 /usr/share/keyrings
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
echo EVENT10_CADDY_KEY_READY=true
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
echo EVENT10_CADDY_REPO_READY=true
apt-get update -y
echo EVENT10_CADDY_APT_UPDATE_OK=true
apt-get -o DPkg::Lock::Timeout=300 install -y caddy
echo EVENT10_CADDY_INSTALLED=true

if ! id zl-event10 >/dev/null 2>&1; then useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin zl-event10; fi
install -d -o root -g zl-event10 -m 0750 /opt/zl-event10
install -d -o zl-event10 -g zl-event10 -m 0750 /var/lib/zl-event10 /var/lib/zl-event10-stream
# The AI journal may predate this service user. Preserve its contents while
# ensuring the unprivileged EVENT10 process can read and append its own memory.
AI_JOURNAL=/var/lib/zl-event10/ai-brain-v1.ndjson
if [ -e "$AI_JOURNAL" ]; then
  chown zl-event10:zl-event10 "$AI_JOURNAL"
  chmod 0600 "$AI_JOURNAL"
fi

FILES="server.mjs manual-engine.mjs ai-brain.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs v7-reversal-review.mjs panel.html readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs v23-reversal-quality.test.mjs v7-reversal-review.test.mjs alert-watch.test.mjs microstructure-signals.test.mjs ai-brain.test.mjs"
for f in $FILES; do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/event10-bot/$f" -o "$STAGE/$f"
  install -o root -g zl-event10 -m 0640 "$STAGE/$f" "/opt/zl-event10/$f"
done
# Install the actual mobile App shell under /app/. The Event10 detail panel is not the App home.
APP_DIR=/opt/zl-mobile-app
install -d -o root -g root -m 0755 "$APP_DIR"
for f in index.html app.js manifest.webmanifest sw.js icon.svg icon-192.png icon-512.png; do
  curl -fsSL --retry 3 --max-time 35 "https://raw.githubusercontent.com/zhoujunejune/pikpakzl/$APP_SHA/mobile-app/$f" -o "$STAGE/app-$f"
done
python3 - "$STAGE/app-app.js" "$STAGE/app-version.json" "$APP_SHA" <<'PY'
from pathlib import Path
import json,re,sys
js=Path(sys.argv[1])
sha=sys.argv[3]
assert re.fullmatch(r"[a-f0-9]{40}",sha)
content=js.read_text()
assert content.count("__ZL_APP_RELEASE_SHA__")==1
js.write_text(content.replace("__ZL_APP_RELEASE_SHA__",sha))
Path(sys.argv[2]).write_text(json.dumps(
    {"commit":sha,"updateType":"web","apkReinstallRequired":False},
    separators=(",",":")))
html=Path(sys.argv[1]).with_name("app-index.html").read_text()
for marker in ("/app/app.js","/app/manifest.webmanifest",'id="panel-event10"'):
    assert marker in html,marker
manifest=json.loads(Path(sys.argv[1]).with_name("app-manifest.webmanifest").read_text())
assert manifest.get("scope")=="/app/" and manifest.get("start_url")=="/app/#event10"
assert "__ZL_APP_RELEASE_SHA__" not in js.read_text()
print("EVENT10_MOBILE_APP_STATIC_BUNDLE_VALID=true")
PY
install -o root -g root -m 0644 "$STAGE/app-index.html" "$APP_DIR/index.html"
install -o root -g root -m 0644 "$STAGE/app-app.js" "$APP_DIR/app.js"
install -o root -g root -m 0644 "$STAGE/app-manifest.webmanifest" "$APP_DIR/manifest.webmanifest"
install -o root -g root -m 0644 "$STAGE/app-sw.js" "$APP_DIR/sw.js"
install -o root -g root -m 0644 "$STAGE/app-icon.svg" "$APP_DIR/icon.svg"
install -o root -g root -m 0644 "$STAGE/app-icon-192.png" "$APP_DIR/icon-192.png"
install -o root -g root -m 0644 "$STAGE/app-icon-512.png" "$APP_DIR/icon-512.png"
install -o root -g root -m 0644 "$STAGE/app-version.json" "$APP_DIR/version.json"
echo EVENT10_MOBILE_APP_STATIC_INSTALLED=true

echo EVENT10_CODE_FILES_INSTALLED=true

NODE=/usr/bin/node
for f in server.mjs manual-engine.mjs ai-brain.mjs pure-signal.mjs pure-signal-v19.mjs multi-timeframe-trend.mjs readonly-candles.mjs microstructure-signals.mjs market-enrichment.mjs price-structure.mjs chinese-display.mjs trade-stream-collector.mjs; do
  "$NODE" --check "/opt/zl-event10/$f"
done
"$NODE" --test /opt/zl-event10/v23-reversal-quality.test.mjs /opt/zl-event10/alert-watch.test.mjs /opt/zl-event10/microstructure-signals.test.mjs /opt/zl-event10/ai-brain.test.mjs
echo EVENT10_CODE_AND_TESTS_OK=true

cat >/etc/systemd/system/zl-event10-signal.service <<'EOF'
[Unit]
Description=Haipai BTC 10-minute Event Contract AI Research Brain and Rule Baseline
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
EnvironmentFile=-/etc/zl-futures-bot-panel.env
Group=zl-event10
Environment=NODE_ENV=production
Environment=EVENT10_PORT=13020
Environment=EVENT10_STATE_FILE=/var/lib/zl-event10/manual-sessions-v2.json
Environment=EVENT10_ALERT_RECEIPTS_FILE=/var/lib/zl-event10/alert-receipts-v1.ndjson
ExecStart=/usr/bin/node /opt/zl-event10/server.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/systemd/system/zl-event10-trade-stream.service <<'EOF'
[Unit]
Description=Haipai EVENT10 Binance USD-M public aggregate trade recorder
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=zl-event10
Group=zl-event10
Environment=EVENT10_STREAM_PORT=13021
Environment=EVENT10_STREAM_STATE=/var/lib/zl-event10-stream
ExecStart=/usr/bin/node --experimental-websocket /opt/zl-event10/trade-stream-collector.mjs
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/var/lib/zl-event10-stream
[Install]
WantedBy=multi-user.target
EOF

cat >/etc/caddy/Caddyfile <<EOF
${HOST} {
  encode zstd gzip
  basic_auth {
    zl ${PANEL_HASH}
  }
  @zl_app_exact path /app
  redir @zl_app_exact /app/ 308
  handle_path /app/* {
    root * /opt/zl-mobile-app
    header Cache-Control "no-store"
    header X-Content-Type-Options "nosniff"
    header X-Frame-Options "DENY"
    header Referrer-Policy "no-referrer"
    header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
    file_server
  }
  handle_path /event10/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /api/* {
    reverse_proxy 127.0.0.1:13020
  }
  handle /healthz {
    reverse_proxy 127.0.0.1:13020
  }
  # The futures bot is an isolated paper-only service on its own loopback port.
  handle /perpetual {
    redir /perpetual/ 308
  }
  handle_path /perpetual/* {
    reverse_proxy 127.0.0.1:13022
  }
  handle / {
    reverse_proxy 127.0.0.1:13020
  }
}
EOF
caddy validate --config /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable --now zl-event10-signal.service zl-event10-trade-stream.service caddy.service
systemctl restart zl-event10-signal.service zl-event10-trade-stream.service
systemctl reload caddy

ready=0
for i in $(seq 1 40); do
  if curl -fsS --max-time 3 http://127.0.0.1:13020/healthz -o "$STAGE/health.json" 2>/dev/null; then ready=1; break; fi
  sleep 1
done
test "$ready" = 1 || { journalctl -u zl-event10-signal -n 40 --no-pager -o cat; exit 41; }
python3 - "$STAGE/health.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
assert d.get('ok') is True, d
print('EVENT10_LOCAL_HEALTH_OK=true')
PY
curl -fsS --max-time 5 http://127.0.0.1:13020/api/status -o "$STAGE/status.json"
python3 - "$STAGE/status.json" <<'PY'
import json,sys
s=json.load(open(sys.argv[1]))
assert s.get('autoTradingEnabled') is False
assert s.get('executionAvailable') is False
assert s.get('aiDecisionMode') == 'INDEPENDENT_UP_DOWN_WAIT_EVERY_10M'
assert s.get('aiBrain',{}).get('enabled') is True
assert s.get('decisionReviewVersion') == 'EVENT10_MIDRANGE_REBOUND_CALIBRATION_V40_20261115'
assert s.get('autoSignalEnabled') is True
print('EVENT10_RULE_ONLY_RUNTIME_OK=true')
print('EVENT10_STRATEGY_VERSION='+str(s.get('decisionReviewVersion')))
print('EVENT10_AUTO_SIGNAL_ENABLED='+str(s.get('autoSignalEnabled')))
print('EVENT10_REAL_TRADING_DISABLED=true')
PY

stream_ready=0
for i in $(seq 1 40); do
  if curl -fsS --max-time 3 http://127.0.0.1:13021/api/health -o "$STAGE/stream.json" 2>/dev/null; then
    if python3 - "$STAGE/stream.json" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
raise SystemExit(0 if d.get('connected') is True and int(d.get('totalSinceProcessStart') or 0)>=2 else 1)
PY
    then stream_ready=1; break; fi
  fi
  sleep 1
done
test "$stream_ready" = 1 || { journalctl -u zl-event10-trade-stream -n 40 --no-pager -o cat; exit 51; }
echo EVENT10_PUBLIC_TRADE_STREAM_CONNECTED=true

code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/event10/")
test "$code" = 401 || { echo EVENT10_AUTH_ROUTE_BAD_STATUS="$code"; exit 61; }
echo EVENT10_AUTH_ROUTE_READY=true
# Confirm the static App route is served by the installed bundle, not the Event10 JSON server.
app_code=$(curl -k -sS --max-time 8 -o /dev/null -w '%{http_code}' --resolve "$HOST:443:127.0.0.1" "https://$HOST/app/")
test "$app_code" = 401 || { echo EVENT10_APP_AUTH_ROUTE_BAD_STATUS="$app_code"; exit 62; }
test -s "$APP_DIR/index.html" && test -s "$APP_DIR/app.js" && test -s "$APP_DIR/version.json"
echo EVENT10_MOBILE_APP_ROUTE_READY=true
echo EVENT10_FRESH_INSTALL_COMPLETE=true
rm -rf "$STAGE"
