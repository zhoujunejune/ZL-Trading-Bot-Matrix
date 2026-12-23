"""Dedicated real-futures control page. Never display simulated positions as live."""
PAGE=r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ZL 合约机器人 · 实盘</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;background:#0d1420;color:#f0f5ff;font-family:system-ui,"PingFang SC",sans-serif}
main{max-width:800px;margin:auto;padding:18px 14px 55px}.card{background:#182335;border:1px solid #30435d;border-radius:16px;margin:14px 0;padding:17px}
h1{font-size:24px;margin:4px 0}h2{font-size:17px;margin:0 0 13px}.muted,small{color:#b2c4df}.row{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin:12px 0}
.good{color:#4ce3ab}.bad{color:#ff8394}.warn{color:#ffd27d}.pill{border:1px solid #406080;border-radius:20px;padding:5px 12px;font-size:13px}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.box{background:#101d2f;border-radius:12px;padding:13px;min-width:0;overflow-wrap:anywhere}
.box small{display:block}.box b{display:block;font-size:19px;margin-top:5px;font-variant-numeric:tabular-nums}
button{border:1px solid #4375ae;border-radius:11px;color:white;background:#196bb6;padding:13px 20px;min-height:50px;font-size:16px;font-weight:700;cursor:pointer}
button.off{background:#632c38;border-color:#ad4d63}button:disabled{opacity:.45;cursor:not-allowed}
nav{display:flex;gap:12px}a{color:#8bc7ff}nav a{padding:10px;border-radius:9px;background:#142742}
#message,#paramMessage{min-height:26px;font-size:14px;margin-top:12px}
.formgrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.formgrid label{display:block;color:#b2c4df;margin-bottom:6px;font-size:13px}
.formgrid select,.formgrid input{background:#0f1e31;border:1px solid #4b6787;border-radius:10px;color:#fff;width:100%;font:inherit;font-size:17px;padding:11px}
@media(max-width:560px){.formgrid{grid-template-columns:1fr}}

@media(max-width:480px){.row button{width:100%}}
</style></head><body><main>
<nav><a href="/dashboard/">合约机器人</a><a href="/prediction/">预测机器人</a><a href="/api-keys/">交易所 API 管理</a></nav>
<div class="row"><div><h1>合约机器人 · 实盘</h1><small>币安 USDⓈ-M · BTCUSDC</small></div><span id="mode" class="pill">读取中</span></div>
<section class="card">
<h2>真实交易总开关</h2><div id="switch" style="font-size:25px;font-weight:800" class="bad">读取中</div>
<div class="row"><button id="start" onclick="toggle(true)">开启实盘自动交易</button><button class="off" id="stop" onclick="toggle(false)">关闭实盘新开仓</button></div>
<div id="message" aria-live="polite"></div>
<small>仅 BTCUSDC 永续。机器人自动维护自己创建的止盈委托，不创建、修改或撤销止损委托；止损由你在币安手动管理。不会接管或撤销你的手动止盈止损。服务重启后实盘开关自动关闭。</small>
</section>
<section class="card" id="live-params">
<h2>每笔开仓投入金额</h2><p class="muted">仅填写每笔投入的保证金，单位 USDC。系统按当前服务器已有杠杆配置计算下单数量；这里不提供也不修改杠杆。</p>
<div class="formgrid" style="grid-template-columns:1fr">
<div><label for="marginUsdc">每笔保证金（USDC）</label>
<input id="marginUsdc" type="number" min="0.01" step="0.01" inputmode="decimal" placeholder="例如：20" oninput="markParamsEdited()"></div>
</div>
<div style="margin:12px 0" class="muted" id="savedParams">正在读取服务器已保存金额…</div>
<button id="saveParams" onclick="saveParams()" disabled>保存每笔投入金额</button>
<div id="paramMessage" role="status" aria-live="polite"></div>
<small>金额仅影响后续新开仓，不改变已有持仓；金额超过当前 USDC 可用余额时不会下单。币安合约数量精度和最小下单量仍然有效。</small>
</section>
<section class="card"><h2>引擎和账户</h2>
<div class="grid"><div class="box"><small>引擎状态</small><b id="engine">—</b></div>
<div class="box"><small>账户交易准备</small><b id="ready">—</b></div>
<div class="box"><small>真实 USDT 可用</small><b id="usdt">—</b></div>
<div class="box"><small>真实 USDC 可用</small><b id="usdc">—</b></div>
</div><div class="muted" id="blocker" style="margin-top:10px"></div></section>
<section class="card"><h2>BTCUSDC 行情（实时价格）</h2><div id="prices" class="grid">加载中…</div>
<small>只监控 BTCUSDC 一个交易品种；持仓上限维持原配置。关闭开关只停止新的开仓，不会替你平仓。</small></section>
<section class="card"><h2>超短线新开仓 · 多空独立扫描</h2><div class="grid">
<div class="box"><small>多头 BUY</small><b id="buy-entry-signal">等待扫描</b><small id="buy-entry-detail">等待服务器诊断</small></div>
<div class="box"><small>空头 SELL</small><b id="sell-entry-signal">等待扫描</b><small id="sell-entry-detail">等待服务器诊断</small></div></div>
<p class="muted" id="entry-scan-summary" style="margin-top:12px">4小时和1小时只作背景；15分钟识别形态，5分钟确认；补仓规则独立。</p></section>
<section class="card"><h2>交易所实盘持仓（机器人止盈 / 手动止损）</h2><div id="positions">加载中…</div>
<small>仅显示机器人已记录并核对的持仓。显示价格和浮动盈亏为估算，订单成交以币安记录为准。</small></section>
<section class="card"><h2>近期实盘平仓记录</h2><div id="trades">加载中…</div>
<small>历史模拟交易不计入实盘盈亏。遇到订单结果不明、未归属真实持仓或交易所 API 异常时暂停新开仓，防止重复下单。</small></section>
<section class="card" id="ai-memory-card"><h2>AI 交易记忆 · 影子研究</h2>
<div class="grid">
<div class="box"><small>已归档信号案例</small><b id="ai-memory-cases">读取中</b></div>
<div class="box"><small>DeepSeek 分析次数</small><b id="ai-memory-decisions">读取中</b></div>
<div class="box"><small>模型 API 状态</small><b id="ai-memory-api">读取中</b></div>
<div class="box"><small>最近 AI 判断</small><b id="ai-memory-latest">—</b></div>
</div>
<div id="ai-memory-channels" class="muted" style="margin-top:12px">正在读取五条入场通道的历史表现…</div>
<div id="ai-validation-metrics" class="muted" style="margin-top:12px">正在读取 15m / 60m 决策后验评估…</div>
<div id="ai-validation-disclaimer" class="muted" style="margin-top:8px;font-size:13px">这是信号产生后的标记价格方向变化统计，不是实际成交盈亏，也不代表真实交易胜率；样本不足时不得据此判断策略有效。</div>
<div class="grid" style="margin-top:12px">
<div class="box"><small>Binance 已实现盈亏（USDC）</small><b id="ai-realized-pnl">等待成交同步</b></div>
<div class="box"><small>成交手续费（USDC）</small><b id="ai-commission">—</b></div>
<div class="box"><small>资金费率（USDC，未分摊）</small><b id="ai-funding">—</b></div>
<div class="box"><small>已完成仓位周期</small><b id="ai-cycles">—</b></div>
</div>
<div id="ai-realized-channels" class="muted" style="margin-top:8px">真实成交通道统计等待订单归因。</div>
<div id="ai-reconciliation-note" class="muted" style="margin-top:8px;font-size:13px">真实成交盈亏需等待只读 Binance 成交同步。</div>
<div id="ai-memory-note" class="muted" style="margin-top:12px;font-size:13px">AI 仅做研究和影子判断，不参与下单。</div>
</section>
</main><script>
const $=id=>document.getElementById(id);let busy=false,paramsDirty=false,paramsAvailable=false,liveActive=false;
const esc=v=>String(v??"—").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=v=>typeof v==="number"&&Number.isFinite(v)?v.toFixed(4):"—";

async function refreshAiMemory(){
 try{
  const r=await fetch("/api/ai-memory",{cache:"no-store"});
  if(!r.ok)throw Error("HTTP "+r.status);
  const d=await r.json();
  $("ai-memory-cases").textContent=String(d.signalCases??0);
  $("ai-memory-decisions").textContent=String(d.aiDecisions??0);
  $("ai-memory-api").textContent=d.apiConfigured?"DeepSeek API 已配置":"未配置 API Key";
  $("ai-memory-api").className=d.apiConfigured?"good":"warn";
  const latest=d.latestDecision;
  $("ai-memory-latest").textContent=latest?(String(latest.action||"待处理")+" · "+String(latest.candidate_side||"")):"暂无判断";
  const channels=d.byChannel||{};
  const entries=Object.entries(channels);
  $("ai-memory-channels").innerHTML=entries.length?entries.map(([name,sides])=>{
   const buy=sides.BUY||{},sell=sides.SELL||{};
   const rate=v=>v.positiveRatePct===null||v.positiveRatePct===undefined?"样本不足":Number(v.positiveRatePct).toFixed(1)+"%";
   return '<div class="box" style="margin:8px 0"><strong>'+esc(name)+'</strong>'+
    '<div class="row"><small>15m方向正收益率 · BUY：'+rate(buy)+'（'+esc(buy.sampled15mCount||0)+' 个样本）</small>'+
    '<small>15m方向正收益率 · SELL：'+rate(sell)+'（'+esc(sell.sampled15mCount||0)+' 个样本）</small></div></div>';
  }).join(""):"尚未积累到有效信号案例；系统会从新信号开始同步。";
  const validation=d.validationByHorizon||{};
  const formatPct=v=>typeof v==="number"&&Number.isFinite(v)?v.toFixed(2)+"%":"样本不足";
  const validationCard=(title,m)=>{
   const quality=m.sampleQuality==="LOW"?"样本量偏少（不足30）":"观察性样本";
   return '<div class="box" style="margin:8px 0"><strong>'+title+'</strong>'+
    '<div class="row"><small>正向比例：'+formatPct(m.positiveRatePct)+'（'+esc(m.positiveCount||0)+' / '+esc(m.sampledCount||0)+'）</small>'+
    '<small>平均方向变化：'+formatPct(m.averageDirectionalChangePct)+'</small></div>'+
    '<small>'+quality+'</small></div>';
  };
  $("ai-validation-metrics").innerHTML=["15m","60m"].map(horizon=>{
   const v=validation[horizon]||{};
   return '<div class="box" style="margin:10px 0"><strong>'+horizon+' 决策后验评估</strong>'+
    '<small>候选信号样本：'+esc(v.candidateSignal?.sampledCount??0)+'；WAIT 决策：'+esc(v.waitDecisionCount??0)+'</small>'+
    validationCard("原始候选信号",v.candidateSignal||{})+
    validationCard("AI 可执行决策（BUY / SELL）",v.aiActionableDecision||{})+
    '</div>';
  }).join("");
  const t=d.tradeReconciliation||{};
  const hasFills=Number(t.fillCount||0)>0;
  $("ai-realized-pnl").textContent=hasFills?
   (t.realizedPnlComplete===false?"历史不完整":fmt(Number(t.realizedPnlUSDC||0))):"等待成交同步";
  $("ai-commission").textContent=hasFills?
   (t.cycleRebuildComplete===false?"部分成交记录":fmt(Number(t.commissionUSDC||0))):"—";
  $("ai-funding").textContent=Number(t.fundingRecordCount||0)>0?fmt(Number(t.fundingUSDC||0)):"—";
  $("ai-cycles").textContent=hasFills?String(t.closedCycles||0)+" 已完成 / "+String(t.openCycles||0)+" 未完成":"—";
  const actualChannels=Object.entries(t.byEntryChannel||{});
  $("ai-realized-channels").innerHTML=actualChannels.length?
   "<strong>真实成交通道净表现（不含未分摊资金费率）</strong>"+actualChannels.map(([name,v])=>
    '<div class="box" style="margin:6px 0"><strong>'+esc(name)+'</strong>'+
    '<div class="row"><small>净已实现：'+fmt(Number(v.netBeforeFundingUSDC||0))+' USDC</small>'+
    '<small>胜率：'+fmt(Number(v.winRatePct||0))+'% · 完成周期：'+esc(v.closedCycles||0)+'</small></div></div>').join(""):
   "真实成交通道统计尚无可归因的已完成仓位周期。历史旧成交不一定有订单关联；新开仓会从成交确认后记录信号关联。";
  $("ai-reconciliation-note").textContent=hasFills?
   "Binance 成交："+String(t.fillCount)+" 笔；已实现盈亏含部分平仓；资金费率仅按 BTCUSDC 品种汇总，未分配到 LONG/SHORT。"+
   (t.cycleRebuildComplete===false?
    "检测到"+String(t.anomalyCount||0)+"条无法完整重建的成交记录（可能是仓位在历史查询窗口开始前已开仓）；总盈亏不完整，不能用于评估策略。":
    t.netAccountingComplete===false?"存在非USDC手续费未换算，净盈亏暂不显示，避免漏算费用。":"")+
   "信号归因："+String(t.signalAttribution||"未关联")+
   "。最后同步："+(t.lastSyncAtMs?new Date(Number(t.lastSyncAtMs)).toLocaleString():"未知"):
   "尚无 Binance 成交数据。需要服务器配置可读取成交历史的 API Key；同步只调用 GET 接口，不会下单。";
  const backup=d.worker?.backup;
  const backupText=!backup?"尚未执行":backup.ok?"最近一次本地备份成功":"最近一次本地备份失败，请检查服务器磁盘/权限";
  $("ai-memory-note").textContent=(d.warning||"")+
   " · Worker："+(d.worker?.running?"运行中":"未运行")+
   " · 真实成交盈亏模块："+(t.realizedTradePnlIntegrated?"已接入，等待/已完成同步":"未接入")+
   " · SQLite 本地备份："+backupText+"（仅本机保留最近7份，不是异地灾备）";
 }catch(e){
  $("ai-memory-api").textContent="暂不可用";
  $("ai-memory-note").textContent="AI 记忆接口读取失败："+e.message;
 }
}

async function refresh(){
 try{
  const r=await fetch("/status",{cache:"no-store"});if(!r.ok)throw Error("HTTP "+r.status);
  const d=await r.json();const on=d.liveTradingEnabled===true;liveActive=on;
  const sizing=d.liveSizing||{};
  paramsAvailable=true;
  if(!paramsDirty){
   $("marginUsdc").value=sizing.margin_usdc===null||sizing.margin_usdc===undefined?"":String(sizing.margin_usdc);
  }
  $("savedParams").textContent=sizing.margin_usdc===null||sizing.margin_usdc===undefined?
   "尚未设置。保存金额后，机器人才能按该金额计算新仓数量。":
   "服务器已保存：每笔保证金 "+Number(sizing.margin_usdc).toFixed(2)+" USDC";
  $("saveParams").disabled=busy||!paramsDirty;
  $("mode").textContent=d.mode==="live"?"真实账户 / 实盘模式":"尚未部署实盘引擎";
  $("switch").textContent=on?"● 实盘新开仓已开启":"● 实盘新开仓已关闭";
  $("switch").className=on?"good":"bad";$("start").disabled=busy||on||d.mode!=="live"||d.halted||!d.workerRunning;
  $("stop").disabled=busy||!on;
  $("engine").textContent=d.workerRunning?"正在运行":"未运行";
  $("engine").className=d.workerRunning?"good":"bad";
  const p=d.preflight||{};
  $("ready").textContent=d.halted?"已安全锁定":p.authenticated?"币安已认证":"待验证";
  $("ready").className=d.halted?"bad":p.authenticated?"good":"warn";
  $("blocker").textContent=d.workerError?"运行异常："+d.workerError:(d.halted?"实时交易已锁定，需要核对交易所订单和日志":(p.blocker||"开启时将进行真实账户仓位、订单和交易权限检查"));
  const assets=(d.futuresWallet||{}).assets||{},usdt=assets.USDT||{},usdc=assets.USDC||{};
  $("usdt").textContent=fmt(usdt.availableBalance)+" USDT";
  $("usdc").textContent=fmt(usdc.availableBalance)+" USDC";
  const prices=(d.latestPrices||{}).symbols||{};
  $("prices").innerHTML=(d.configuredSymbols||["BTCUSDT","ETHUSDT","BTCUSDC"]).map(k=>{
   const q=prices[k]||{};
   return '<div class="box"><small>'+esc(k)+'</small><b>'+fmt(q.price)+'</b><small>'+ (q.stale?"行情过期":"行情有效")+'</small></div>';
  }).join("");
  const scan=d.liveSignal||{},sides=scan.newEntryDiagnostics?.sideDiagnostics||{};
  for(const [side,prefix] of [["BUY","buy"],["SELL","sell"]]){
   const item=sides[side]||{},candidate=item.signal||null;
   const status=item.status==="SIGNAL"&&item.signalFresh!==false?"有效候选":item.status==="STALE"?"形态已过期":"等待条件";
   const channel=({TREND_CONTINUATION:"趋势延续",TREND_PULLBACK:"顺势回踩",COUNTERTREND_REVERSAL:"短线反转",SHORT_TERM_BREAKOUT:"短线突破"})[item.entryChannel]||"未形成通道";
   $(prefix+"-entry-signal").textContent=status+" · "+channel;
   $(prefix+"-entry-detail").textContent=candidate?("信号价 "+fmt(candidate.price)+" · "+(candidate.setup15||"")):(item.reason||"等待该方向信号");
  }
  $("entry-scan-summary").textContent=(scan.reason||"等待新开仓扫描")+" · "+(scan.strategyVersion||d.strategyVersion||"策略版本待确认");
  const poses=d.positionDetails||[];
  $("positions").innerHTML=poses.length?poses.map(p=>
   '<div class="box" style="margin:8px 0"><div class="row"><strong>'+esc(p.symbol)+'</strong><strong class="'+(p.side==="BUY"?"good":"bad")+'">'+(p.side==="BUY"?"多单":"空单")+'</strong></div>'+
   '<div class="grid"><div><small>真实持仓均价</small><b>'+fmt(p.entryPrice)+'</b></div><div><small>实时标记价</small><b>'+fmt(p.markPrice)+'</b></div>'+
   '<div><small>机器人止盈触发价</small><b>'+fmt(p.takeProfitPrice)+'</b></div>'+
   '<div><small>持仓数量</small><b>'+fmt(p.quantity)+'</b></div>'+
   '<div><small>预计止盈净利润（估算）</small><b>'+fmt(p.takeProfitEstimatedNetProfitUSDC)+' USDC</b></div>'+
   '<div><small>最低净利润要求</small><b>'+fmt(p.takeProfitMinNetProfitUSDC)+' USDC</b></div>'+
   '<div><small>止盈委托跟踪</small><b>'+(p.takeProfitTracked?("已记录 Algo ID "+esc(p.takeProfitAlgoId)):"尚无机器人止盈ID")+'</b></div>'+
   '<div><small>最低利润兜底调整</small><b>'+(p.takeProfitFloorAdjusted===true?"已调整":p.takeProfitFloorAdjusted===false?"未调整":"待同步")+'</b></div></div>'+
   '<div class="muted" style="margin-top:10px;font-size:13px">'+
   (p.takeProfitStructureFallbackReason?("结构位回退："+(String(p.takeProfitStructureFallbackReason).startsWith("structure_lookup_error:")?"K线查询异常，已切换最低净利润兜底":"未找到有效结构位，已切换最低净利润兜底")):
   (p.takeProfitStructureFallback?"已使用最低净利润兜底":"当前使用结构止盈或等待止盈诊断同步"))+
   '</div><small>预计净利润为后端按手续费与滑点模型估算，不代表实际成交收益；Algo ID仅表示机器人记录的委托标识，不等于交易所实时状态确认。</small></div>').join(""):"当前没有机器人确认持有的实盘仓位";
  const hist=d.history||[];
  $("trades").innerHTML=hist.length?hist.slice().reverse().map(t=>
    '<div class="row"><span>'+esc(t.symbol)+'</span><small>'+esc(t.reason)+' · '+new Date(t.at*1000).toLocaleString()+'</small></div>').join(""):"暂无实盘平仓";
 }catch(e){$("engine").textContent="无法连接";$("message").textContent="获取状态失败："+e.message}
}
function markParamsEdited(){
 paramsDirty=true;
 $("paramMessage").textContent="参数已修改，尚未保存；当前交易仍使用服务器原参数。";
 $("saveParams").disabled=busy||!paramsAvailable;
}
async function saveParams(){
 if(busy||!paramsAvailable)return;
 const margin=Number($("marginUsdc").value);
 if(!Number.isFinite(margin)||margin<=0||margin>1000000000){
  $("paramMessage").textContent="请输入大于 0 的有效 USDC 金额。";return;
 }
 if(liveActive&&!confirm("实盘已经开启。确认将后续每笔新仓保证金改为 "+margin.toFixed(2)+" USDC？现有持仓不会变化。"))return;
 busy=true;$("saveParams").disabled=true;
 $("paramMessage").textContent="正在保存每笔保证金…";
 try{
  const res=await fetch("/api/control",{method:"POST",credentials:"same-origin",
   headers:{"Content-Type":"application/json","X-ZL-Control":"v1"},
   body:JSON.stringify({action:"set_margin",payload:{margin_usdc:margin}})});
  const answer=await res.json();
  if(!res.ok||!answer.ok)throw Error(answer.error||"保存失败");
  paramsDirty=false;
  $("paramMessage").textContent="保存成功！下一笔符合条件的新仓将按该保证金金额计算数量。";
 }catch(e){$("paramMessage").textContent="保存失败："+e.message}
 finally{busy=false;await refresh()}
}
async function toggle(enabled){
 if(busy)return;
 if(enabled&&paramsDirty){$("message").textContent="请先保存新设置的杠杆与投资比例，再开启实盘。";return}
 if(enabled&&!confirm("确认开启 BTCUSDC 永续实盘开仓？机器人会按策略开仓并自动维护机器人自己的止盈委托；不会创建、修改或撤销止损委托，止损由你自行管理。请确认账户与风险。"))return;
 busy=true;$("start").disabled=true;$("stop").disabled=true;$("message").textContent="正在校验账户并保存…";
 try{
  const r=await fetch("/api/control",{method:"POST",credentials:"same-origin",
   headers:{"Content-Type":"application/json","X-ZL-Control":"v1"},
   body:JSON.stringify({action:enabled?"live_on":"live_off"})});
  const j=await r.json();if(!r.ok)throw Error(j.error||"操作失败");
  $("message").textContent=enabled?"BTCUSDC 实盘开仓已授权；下一条有效信号可提交开仓单":"已关闭新的实盘开仓";
 }catch(e){$("message").textContent="操作失败："+e.message}
 finally{busy=false;await refresh()}
}
refresh();setInterval(refresh,5000);refreshAiMemory();setInterval(refreshAiMemory,15000);
</script></body></html>"""
