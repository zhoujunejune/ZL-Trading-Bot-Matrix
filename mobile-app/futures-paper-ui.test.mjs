import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const html=fs.readFileSync(new URL("./index.html",import.meta.url),"utf8");
const js=fs.readFileSync(new URL("./app.js",import.meta.url),"utf8");

test("futures panel contains live controls and no simulation interface",()=>{
  assert.ok(html.includes('id="futuresLiveOn"')&&html.includes('id="futuresLiveOff"'));
  assert.ok(html.includes('id="panel-futures"'));
  for(const term of ["futuresResume","futuresPause","futuresPaperWalletCard","futuresPaperEquity","开启模拟交易","关闭模拟交易"])
    assert.ok(!html.includes(term),term);
  assert.ok(!js.includes("futuresControl("));
  assert.ok(!js.includes("simulatedBalance"));
});

test("real Binance futures wallet balances remain visible",()=>{
  for(const id of ["futuresRealWalletCard","futuresRealUsdt","futuresFreeUsdt",
    "futuresRealUsdc","futuresFreeUsdc","futuresRealTotal","futuresWalletState"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["s.futuresWallet","assets.USDT","assets.USDC","usdt.walletBalance",
    "usdc.walletBalance","usdt.availableBalance","usdc.availableBalance"])
    assert.ok(js.includes(field),field);
});

test("live-only status and trade history do not fall back to paper PnL",()=>{
  for(const id of ["futuresState","futuresLiveState","futuresPositions","futuresClosed",
    "futuresPnL","futuresPositionList","futuresHistory","futuresLossStreak"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["s.livePositions","s.liveTrades","s.liveRealizedPnL",
    "s.liveClosedTrades","s.liveConsecutiveLosses"])
    assert.ok(js.includes(field),field);
  assert.ok(!js.includes("s.simulatedPnL"));
  assert.ok(!js.includes("s.simulatedBalance"));
});

test("real trading requires explicit confirmation; automatic consecutive-loss lock is disabled in entry-only mode",()=>{
  assert.ok(js.includes('futuresLiveControl(true)')&&js.includes('futuresLiveControl(false)'));
  assert.ok(js.includes('action:enabled?"live_on":"live_off"'));
  assert.ok(js.includes('s.dailyStopLossLimit==null?null:Number(s.dailyStopLossLimit)'));
  assert.ok(js.includes('lossLimit===null?"不启用自动止损次数锁定"'));
  assert.ok(!js.includes('Number(s.dailyStopLossLimit)||10'));
  assert.ok(js.includes('liveOn.disabled=futuresControlBusy||!liveReady||s.liveHalted===true||s.halted===true||liveEnabled'));
  assert.ok(js.includes('liveOff.disabled=futuresControlBusy||!liveReady||!liveEnabled'));
});

test("signal direction and current strategy panel remain available",()=>{
  assert.ok(html.includes('id="eSignal"'));
  assert.ok(html.includes('id="eReason"'));
  assert.ok(html.includes('id="eLiveModelName"'));
  assert.ok(js.includes('put("eSignal"'));
});

test("live readiness code is not shown as an unresolved restriction after owner confirmation",()=>{
  assert.ok(js.includes('blocker==="ready_for_explicit_owner_confirmation"&&live'));
  assert.ok(js.includes("负责人确认已生效；实盘下单开关已开启"));
  assert.ok(js.includes('blocker==="ready_for_explicit_owner_confirmation"&&!live'));
  assert.ok(js.includes("等待你在 App 点击“开启实盘”完成最终确认"));
  assert.ok(js.includes('else if(blocker) notice="实盘尚未满足开启条件："+blocker'));
});

test("live panel accurately displays structural TP-only and preserves manual stop ownership",()=>{
  assert.ok(html.includes("按最近5根已收盘15分钟K线结构设置止盈"));
  assert.ok(html.includes("机器人不设置止损"));
  assert.ok(js.includes("止损由本人管理，机器人不设置止损"));
  assert.ok(!html.includes("每日亏损锁定"));
  assert.ok(!html.includes("止损次数锁定"));
  assert.ok(html.includes("最低预估净利润为总持仓名义价值的0.6%"));
  assert.ok(js.includes('V4.3趋势优先双向短线'));
  assert.ok(js.includes('补仓独立判断，距离门槛8%/10%'));
});

test("live panel exposes current signal scan and swing strategy diagnostics",()=>{
  for(const id of ["futuresSignalStatus","futuresSignalSide","futuresSignalPrices","futuresSignalStops",
    "futuresCheck4h","futuresCheck1h","futuresCheck15m","futuresCheck5m","futuresCheck1hTP","futuresCheckAdd",
    "futuresBollingerContext","futuresTargetPrice","futuresEstimatedTp","futuresEstimatedNet","futuresTpEstimateStatus","futuresSignalReason",
    "futuresPriceLocation","futuresMicroTiming1m","futuresMicroPullbackPath"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["s.liveSignal","scan.reason","scan.checks","scan.updatedAt"])
    assert.ok(js.includes(field),field);
});

test("futures check cards never pass an empty CSS class token",()=>{
  assert.ok(js.includes('const tone=/^通过/.test(message)?"pass":/^未满足|等待|数据不足/.test(message)?"wait":null;'));
  assert.ok(js.includes("if(tone)card.classList.add(tone);"));
  assert.ok(!js.includes('card.classList.add(/^通过/.test(message)?"pass":/^未满足|等待|数据不足/.test(message)?"wait":"")'));
});

test("live panel diagnostics show V4 dual-side timeframes and balanced TP V2.0",()=>{
  for(const id of ["futuresCheck4h","futuresCheck1h","futuresCheck15m","futuresCheck5m","futuresCheck1hTP"]) assert.ok(html.includes(`id="${id}"`),id);
  assert.ok(js.includes('["4h","1h","15m","5m"].map(tf=>tf+'));
  for(const key of ["4小时主趋势","1小时趋势背景","15分钟入场形态","5分钟辅助确认"]) assert.ok(js.includes(key),key);
  for(const label of ["4小时趋势背景（不作反向否决）","1小时结构背景（不作硬门槛）","15分钟多空入场形态","5分钟多空方向确认"])
    assert.ok(html.includes(label),label);
  assert.ok(js.includes('checks["5分钟辅助确认"]??checks["5分钟入场触发"]'));
  assert.ok(js.includes('s.tpPolicyVersion==="BTCUSDC_TP_BALANCED_V2_0"'));
  assert.ok(html.includes("动态止盈策略版本（后台实时状态）"));
  assert.ok(js.includes("FUTURES_V4_3_STRATEGY_VERSION"));
  assert.ok(js.includes("BTCUSDC_SCALP_V4_3_SHORT_TERM_TREND_PRIORITY_DUAL_SIDE_15M_5M_1M_AUX_TP_PCT_FLOOR"));
  assert.ok(js.includes("FUTURES_V4_2_STRATEGY_VERSION")); // Legacy API compatibility label remains recognized.
  assert.ok(js.includes("FIVE_MINUTE_PULLBACK"));
  assert.ok(js.includes("scan.klineCount") && js.includes("scan.requiredKlines"));
});


test("live futures UI exposes the 0.6% TP floor without inventing old-position estimates",()=>{
  for(const label of ["止盈净利润底线","当前止盈预计净利润","利润下限外移","旧仓未记录"])
    assert.ok(js.includes(label),label);
  for(const field of ["tp_min_net_profit_usdc","tp_min_net_profit_pct","tp_position_notional_usdc","tp_estimated_net_profit_usdc","tp_floor_adjusted"])
    assert.ok(js.includes(field),field);
  assert.ok(js.includes('Number(positionNotional).toFixed(2)'));
  assert.ok(js.includes('Number(minProfitPct).toFixed(2)'));
  assert.ok(js.includes('Number(estimated).toFixed(4)+" USDC"'));
  assert.ok(js.includes(':"旧仓未记录，暂不可估算"'));
  assert.ok(js.includes(':"旧仓未记录"'));
  assert.ok(html.includes("最低预估净利润按总持仓名义价值的0.6%计算"));
  assert.ok(html.includes("按最近5根已收盘15分钟K线结构计算"));
  assert.ok(html.includes("持仓30分钟首次复核、60分钟第二次复核"));
  assert.ok(html.includes("此后每根新15分钟收盘K线复核"));
  assert.ok(!html.includes("0.7%"));
  assert.ok(!js.includes("0.7%"));
  assert.ok(!html.includes("最近12根已收盘1小时"));
  assert.ok(!js.includes("最近12根已收盘1小时"));
  assert.ok(!html.includes("每日亏损锁定"));
  assert.ok(!html.includes("止损次数锁定"));
});

test("futures position capacity is shown independently for long and short, up to three each",()=>{
  assert.ok(html.includes("多空各最多3笔（合计最多6笔）"));
  assert.ok(js.includes('longCount+"/3（剩余 "+Math.max(0,3-longCount)'));
  assert.ok(js.includes('shortCount+"/3（剩余 "+Math.max(0,3-shortCount)'));
  assert.ok(js.includes('p.positionSide||p.side'));
  assert.ok(!html.includes("多单1笔 + 空单1笔"));
  assert.ok(!js.includes("多单1笔 + 空单1笔"));
});

test("futures TP diagnostics separate confirmed structure, pre-entry estimate and recorded order",()=>{
  for(const label of ["已确认摆动结构参考价","预计止盈挂单价","预计止盈净利润"])
    assert.ok(html.includes(label),label);
  for(const id of ["futuresTargetPrice","futuresEstimatedTp","futuresEstimatedNet","futuresTpEstimateStatus"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["structureTargetPrice","estimatedTakeProfitPrice","estimatedTakeProfitNetUSDC","estimatedTakeProfitStatus"])
    assert.ok(js.includes(field),field);
  assert.ok(js.includes("原始摆动结构参考价"));
  assert.ok(js.includes("当前止盈委托价"));
  assert.ok(js.includes("tp_algo_id"));
});


test("directional capacity uses backend fill-ledger entryCount rather than aggregate position row count",()=>{
  assert.ok(js.includes('p?.entryCount??p?.entry_count'));
  assert.ok(js.includes('reduce((sum,p)=>sum+entryCountOf(p),0)'));
  assert.ok(js.includes('side+" · BTCUSDC · "+filledEntries+"/3笔"'));
  assert.ok(html.includes("真实成交加仓笔数（n/3）"));
});

test("futures app exposes per-direction add-entry monitoring and trigger history",()=>{
  for(const id of ["futuresAddMonitorCard","futuresAddMonitor","futuresAddHistory"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["s.addEntryMonitor","m.currentAdverseDistanceUSDC","m.requiredDistanceUSDC","m.currentAdverseDistancePct","m.requiredDistancePct",
    "m.thresholdTriggered","m.signalMatched","m.reason","s.addEntryHistory"])
    assert.ok(js.includes(field),field);
  for(const label of ["等待价格距离","等待策略信号","补仓条件满足","价格距离条件","同向策略信号"])
    assert.ok(js.includes(label),label);
  assert.ok(js.includes('APP_VERSION="1.11.2"'));
  assert.ok(js.includes('m.activation.requiredDistancePct'));
  assert.ok(js.includes('m.activation.distancePct'));
});


test("add-entry monitor displays backend eligibility and trigger history",()=>{
  for(const id of ["futuresAddMonitor","futuresAddHistory","futuresAddMonitorCard"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["addEntryMonitor","addEntryHistory","thresholdTriggered","signalMatched",
    "currentAdverseDistanceUSDC","requiredDistanceUSDC","currentAdverseDistancePct","requiredDistancePct","WAIT_SIGNAL","READY"])
    assert.ok(js.includes(field),field);
  for(const label of ["补仓监控 · 实时条件判断","补仓触发记录","等待价格距离","等待策略信号","补仓条件满足"])
    assert.ok(html.includes(label)||js.includes(label),label);
});


test("add-entry V2 UI shows ATR reference, signal age and execution lifecycle history",()=>{
  for(const label of ["1小时ATR参考","当前偏离/ATR","信号年龄","距离与同向信号均满足","补仓真实成交","补仓执行异常"])
    assert.ok(js.includes(label),label);
  assert.ok(js.includes('APP_VERSION="1.11.2"'));
});


test("V4 UI exposes independent BUY/SELL diagnostics and four entry channels",()=>{
 assert.ok(js.includes("BTCUSDC_SCALP_V4_DUAL_SIDE_15M_5M_TREND_REVERSAL_BREAKOUT_TP_PCT_FLOOR"));
 for(const id of ["futuresBuyEntrySignal","futuresBuyEntryDetails","futuresSellEntrySignal","futuresSellEntryDetails",
  "futuresTrendPath","futuresPullbackPath","futuresReversalPath","futuresBreakoutPath"])
  assert.ok(html.includes('id="'+id+'"'),id);
 for(const field of ["newEntryDiagnostics","sideDiagnostics","newEntrySignalSides","newEntryCandidates","COUNTERTREND_REVERSAL","SHORT_TERM_BREAKOUT"])
  assert.ok(js.includes(field),field);
 assert.ok(html.includes("4小时趋势背景（不作反向否决）"));
 assert.ok(html.includes("逆势短线反转通道（多空）"));
});;

test("V3.2 UI separates the new-entry and add-entry signal explanations",()=>{
 assert.ok(js.includes('独立信号V3.2'));
 assert.ok(js.includes('m.addSignalChecks?.["15分钟补仓形态"]'));
 assert.ok(js.includes('m.addSignalChecks?.["5分钟补仓确认"]'));
 assert.ok(js.includes('m.addSignalReason||m.reason'));
 assert.ok(js.includes('m.addSignalChecks?.["追价保护"]'));
 assert.ok(js.includes('m.addSignalSetup'));
 assert.ok(js.includes('m.addSignalTrigger'));
 assert.ok(js.includes("15分钟主形态类型"));
 assert.ok(js.includes("5分钟触发类型"));
});


test("per-direction add-entry margin is locked to first entry at 100/110/120 percent",()=>{
  assert.ok(html.includes("每个方向首笔开仓的保证金"));
  assert.ok(html.includes("第二笔补仓按首笔金额的110%"));
  assert.ok(html.includes("第三笔按120%"));
  assert.ok(js.includes("m.firstEntryMarginUSDC"));
  assert.ok(js.includes("m.nextEntryMarginUSDC"));
  assert.ok(js.includes("m.secondEntryMarginUSDC"));
  assert.ok(js.includes("m.thirdEntryMarginUSDC"));
  assert.ok(js.includes('APP_VERSION="1.11.2"'));
});

test("futures add-entry monitor shows first-entry margin base and fixed 110/120 percent schedule",()=>{
  assert.ok(html.includes("每个方向首笔开仓的保证金"));
  assert.ok(html.includes("第二笔补仓按首笔金额的110%"));
  assert.ok(html.includes("第三笔按120%"));
  for(const field of ["m.firstEntryMarginUSDC","m.nextEntryMarginUSDC","m.secondEntryMarginUSDC","m.thirdEntryMarginUSDC"])
    assert.ok(js.includes(field),field);
  assert.ok(js.includes('APP_VERSION="1.11.2"'));
});

test("AI research panel is available in the mobile app and remains read-only",()=>{
  assert.ok(html.includes('id="panel-ai"'));
  assert.ok(html.includes('data-go="ai"'));
  assert.ok(html.includes("AI 研究"));
  assert.ok(js.includes('fetch("/futures/api/ai-memory"'));
  assert.ok(js.includes('function refreshAiResearch()'));
  assert.ok(js.includes('APP_VERSION="1.11.2"'));
  assert.ok(html.includes("AI 不会开仓、补仓、平仓"));
});


test("futures status polling cannot lock out live controls and all control requests have timeouts",()=>{
  assert.ok(js.includes("let futuresStatusBusy=false;"));
  assert.ok(js.includes("let futuresControlBusy=false;"));
  assert.ok(js.includes("liveOn.disabled=futuresControlBusy||!liveReady"));
  assert.ok(js.includes("liveOff.disabled=futuresControlBusy||!liveReady"));
  assert.ok(js.includes("fetchFuturesWithTimeout(\"/futures/status\""));
  assert.ok(js.includes("fetchFuturesWithTimeout(\"/futures/api/control\""));
  assert.ok(js.includes("实盘开关请求超时，操作结果未确认"));
});
