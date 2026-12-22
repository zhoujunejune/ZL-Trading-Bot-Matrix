# Haipai AI Trading Memory (shadow-only)

## Purpose

This service gives DeepSeek durable external memory. DeepSeek Chat Completions is stateless: this application stores evidence in SQLite and retrieves it for each new analysis. It does not fine-tune or modify model weights.

## Components

- \`signal-audit.sqlite3\`: existing append-only signal observations; read as a source.
- \`ai-trading-memory.sqlite3\`: separate private database containing synchronized signal cases and AI decisions.
- \`ai_trading_memory.py\`: sync, similarity retrieval, descriptive statistics, DeepSeek JSON analysis, and forward-price validation.
- \`serve.py\`: starts a research-only worker in live-engine mode and exposes read-only \`GET /api/ai-memory\`.
- \`live_dashboard.py\`: displays memory and shadow-analysis status.
- The worker creates an integrity-checked SQLite online backup once per day for both memory databases under `/var/lib/zl-futures-bot/backups`, retaining the latest seven daily copies per database. Backups are local-only; they do not protect against instance/disk loss and are not off-site disaster recovery.

## Configuration

The production systemd unit already loads the optional environment file:

\`/etc/zl-futures-bot-panel.env\`

Add the API key there on the server (never commit it to GitHub):

\`DEEPSEEK_API_KEY=<your key>\`

Optional:

- \`DEEPSEEK_MODEL=deepseek-flash\` (default)
- \`AI_MEMORY_DB_PATH=/var/lib/zl-futures-bot/ai-trading-memory.sqlite3\`
- \`SIGNAL_AUDIT_DB_PATH=/var/lib/zl-futures-bot/signal-audit.sqlite3\`

The memory worker syncs local signal observations even if no DeepSeek key is configured. Without the key, it makes no DeepSeek network request and the dashboard reports that the API is not configured. After adding the key, a controlled service restart is required for systemd to load the environment variable. This code change alone does not deploy or restart production.

## Memory and evaluation semantics

- Historical cases are retrieved by side, entry channel, trend, setup, trigger, and countertrend flag. Eligible ADD signals are stored as separate candle-pair events from NEW-entry signals, with an ADD-specific event ID and the `INDEPENDENT_ADD_SIGNAL_V2` channel; only add candidates that pass the direction/distance execution gate are captured. If a candle-pair record was first seen as WAIT and becomes a valid SIGNAL later in the same pair, the audit row is promoted once and its forward-price baseline is reset to the actual signal observation. The memory sync then refreshes the promoted event's timestamp, channel, setup, and signal price; otherwise a stale WAIT snapshot could hide a real candidate from AI retrieval.
- Channel statistics use sampled 15-minute forward directional price movement.
- AI decisions are stored once per source signal and include the model, prompt version, complete input context, action, confidence, rationale, risk flags, and evidence IDs. Returned evidence IDs are restricted to cases actually retrieved.
- AI decisions are sampled at 15 and 60 minutes using forward mark-price movement.
- Transient DeepSeek failures are retried for the same signal with bounded exponential backoff (30s, 60s, 120s, 240s), at most four retries and only while the source signal remains within the 10-minute freshness window. Successful decisions remain unique per source event.
- If a worker stops after writing a PENDING decision but before persisting the response, that abandoned lease is reclaimed after 60 seconds on the next worker cycle; retry count remains bounded.
- Missing required fill fields, malformed/non-finite numeric values, invalid timestamps, non-positive quantity/price, negative commission, or invalid trade/position-side data abort the entire sync transaction without advancing the cursor. Missing/non-USDC commission assets are treated as unconverted, not assumed to be USDC.
- Binance USD-M `userTrades` currently exposes only the most recent three months of history (the API changelog changed this on 2026-08-26). The reconciler requests a maximum 90-day initial window, split into no-more-than-seven-day chunks, and recursively splits any saturated 1000-row response rather than silently accepting truncation.
- `userTrades` supplies per-fill `realizedPnl`, `commission`, `commissionAsset`, `positionSide`, `orderId`, and trade IDs. The reconciler rebuilds each HEDGE LONG/SHORT position cycle and computes realized PnL less USDC commissions; adds and partial reductions remain within the same cycle.
- `FUNDING_FEE` income is shown separately at BTCUSDC account/symbol level. Binance income rows do not provide a reliable LONG/SHORT position-side key, so funding is **not** falsely allocated to an individual cycle.
- If a fill's commission asset is not USDC or is missing, the module does not invent an exchange rate or assume USDC: gross realized PnL and known USDC fees remain visible, but net PnL/win rate are withheld for affected cycles until fee conversion can be supported.
- If the history window begins in the middle of an already-open position, an orphan reduction or other invalid fill is recorded as an anomaly. The account-level realized/net total is marked incomplete, and DeepSeek is prevented from consuming channel PnL while cycle reconstruction has anomalies. The dashboard explicitly flags incomplete history.
- New confirmed entries and adds now persist an exact Binance `orderId → source event / strategy version / entry channel / NEW-or-ADD` mapping immediately after fill confirmation. NEW and ADD use distinct event IDs for the same side/candle pair, so a fill cannot be linked to the wrong signal type. The reconciler joins that mapping to `userTrades.orderId`. If the fill was already synchronized, the link transaction backfills its attribution immediately without waiting for another Binance history query.
- Old fills from before this linkage was introduced remain unattributed; cycles with missing or mixed channel/version metadata are excluded from channel performance rather than guessed.
- Signal-forward and AI mark-price observations remain distinct from realized trade PnL.
- A sample count below 30 is labelled LOW; observed historical rates are not treated as a proven predictive edge.
- The model is only called for fresh audited \`SIGNAL\` candidates, at most one new analysis per worker cycle. No periodic calls are made on every tick.

## Safety boundary

This module does not import the order engine, does not call Binance order endpoints, and cannot place, modify, or cancel orders. It does not change leverage, margin, add-entry thresholds, TP, SL, live switch, or V4.3 strategy decisions. DeepSeek output is stored as shadow research only.

## Verification

Run:

\`python -m unittest discover -s futures-bot-v1 -v -p 'test_*.py'\`

The CI workflow also compiles the backend and checks that this module contains no order API calls.
