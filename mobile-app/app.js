/* ZL EVENT10-only app — browser-only client; no exchange credentials or order calls. */
"use strict";
const APP_DEPLOY_SHA="__ZL_APP_RELEASE_SHA__"; // Replaced with immutable commit SHA at Alibaba deployment.
const APP_VERSION="1.4.0"; // Stable signal + on-device manual real-trade journal.
const $=id=>document.getElementById(id);
const state={busy:false,manualBusy:false,lastEvent:[],eventRecords:[],eventTotal:0,eventPageSize:25,eventHistoryBusy:false,eventHistorySignature:'',homeHistorySignature:'',eventHistoryError:null,eventRefreshBusy:false,eventOnline:false,eventLedgerOnline:false,eventLedgerLastSyncAt:0,eventLedgerSettledCount:null,eventLastStatus:null,eventLastStatusAt:null,eventLastError:null,eventEpoch:0,eventFetchController:null,eventRetryTimer:null,eventRetryDelayMs:1200,eventLastResumeAt:0,eventLifecycle:"foreground"};
let EVENT10_FREQ_OPTIMIZED_VERSION=null; // Adopt only the version confirmed by both live APIs.
function put(id,value){
 const el=$(id);if(el)el.textContent=value===null||value===undefined||value===""?"—":String(value);
}
function stamp(ms){
 const n=Number(ms);
 if(!Number.isFinite(n)||n<=0)return "—";
 return new Date(n).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false,month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit"});
}
function dir(x){
 return x==="UP"?"看涨 ↑":x==="DOWN"?"看跌 ↓":x==="WAIT"?"观望":x==="THINKING"?"分析中":x==="OBSERVED"?"已记录":"无信号";
}
function pct(n,d){
 return Number.isInteger(n)&&Number.isInteger(d)&&d>0&&n>=0&&n<=d?(100*n/d).toFixed(1)+"%":"—";
}
function pill(id,tone,text){
 const el=$(id);if(!el)return;
 el.className="pill"+(tone==="good"?" good":tone==="bad"?" bad":"");
 el.textContent=text;
}
function node(tag,cls,t){
 const el=document.createElement(tag);
 if(cls)el.className=cls;
 if(t!==undefined)el.textContent=String(t);
 return el;
}
// These are public-index reference prices, NOT event-contract strike/settlement prices.
function eventIndexPrice(v){
 const value=Number(v);
 return v===null||v===undefined||v===""||!Number.isFinite(value)||value<=0?
   "—":value.toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:8});
}
function eventPriceComparison(r){
 const open=Number(r?.openPrice),close=Number(r?.closePrice);
 const goodOpen=r?.openPrice!==null&&r?.openPrice!==undefined&&Number.isFinite(open)&&open>0;
 const goodClose=r?.closePrice!==null&&r?.closePrice!==undefined&&Number.isFinite(close)&&close>0;
 if(!goodOpen||!goodClose){
  if(r?.settlementStatus==="UNVERIFIABLE_PRICE_NEAR_EXPIRY")
   return {ready:false,outcome:"到期数据不足，无法核验",change:"—",tone:"warning"};
  return {ready:false,outcome:Number.isFinite(r?.expiresAt)&&Date.now()>r.expiresAt?
    "到期核验处理中":"等待10分钟到期核验",change:"—",tone:"warning"};
 }
 const delta=(close/open-1)*100;
 const change=(delta>0?"+":"")+delta.toFixed(5)+"%";
 const known=r?.settlementStatus!==null&&r?.settlementStatus!==undefined;
 if(!known)return {ready:false,outcome:"到期价格已采集，核验尚未确认",change,tone:"warning"};
 if(r.proxyOutcome==="FLAT"||close===open)
  return {ready:true,outcome:"指数价格持平（不计胜率）",change,tone:"warning"};
 if(r.proxyHit===true)return {ready:true,outcome:"指数代理命中",change,tone:"uptext"};
 if(r.proxyHit===false)return {ready:true,outcome:"指数代理未命中",change,tone:"downtext"};
 return {ready:false,outcome:"核验结果尚未确认",change,tone:"warning"};
}
function renderRecords(id,items){
 const root=$(id);root.replaceChildren();
 if(!items.length){
  root.append(node("div","mini","当前策略暂无已保存的有效方向信号。"));
  return;
 }
 for(const r of items){
  const wrap=node("div","record"),head=node("div","record-head");
  wrap.dataset.eventId=String(r.id);
  const title=node("div","record-title",dir(r.direction));
  if(r.direction==="UP")title.classList.add("uptext");
  if(r.direction==="DOWN")title.classList.add("downtext");
  head.append(title,node("span","mini",stamp(r.openedAt||r.checkedAt)));
  wrap.append(head);
  const pricePair=node("div","record-signal-grid");
  for(const [label,value] of [["信号锁定指数价",eventIndexPrice(r.openPrice)],
    ["10分钟后指数价",eventIndexPrice(r.closePrice)]]){
   const block=node("div","record-price-block");
   block.append(node("div","record-price-label",label),node("div","record-price-value",value));
   pricePair.append(block);
  }
  wrap.append(pricePair);
  const info=eventPriceComparison(r),comparison=node("div","record-comparison");
  comparison.append(node("span","record-change",info.change),
    node("span","record-outcome "+info.tone,info.outcome));
  wrap.append(comparison);
  const planned=Number.isFinite(r.expiresAt)?stamp(r.expiresAt):"—";
  const sampled=Number.isFinite(r.closeObservedAt)?stamp(r.closeObservedAt):"—";
  const motion=typeof r.change3mPct==="number"?r.change3mPct.toFixed(5)+"%":"—";
  const trigger=r.trigger==="AUTO"?"自动":"手动";
  wrap.append(node("div","record-note",trigger+" · 3分钟净涨跌 "+motion));
  wrap.append(node("div","record-note","信号时间 "+stamp(r.openedAt)+" · 非事件合约真实下单价格"));
  wrap.append(node("div","record-note","预定核验 "+planned+
    " · 实际采样 "+sampled+" · 仅币安指数代理对比，非事件合约官方结算"));
  root.append(wrap);
 }
}
// A WebView may abort an in-flight fetch when switching to another app.
// Distinguish that expected lifecycle cancellation from an actual server error.
function isExpectedCancellation(error){
 const text=String(error?.message||error||"").toLowerCase();
 return error?.name==="AbortError"||error?.name==="TimeoutError"||
   text.includes("aborted")||text.includes("aborterror")||
   text.includes("cancelled")||text.includes("canceled");
}
async function api(url,timeout=6500,lifecycleSignal=null){
 const controller=new AbortController();
 const cancel=()=>controller.abort();
 if(lifecycleSignal?.aborted){
  const error=new Error("PAGE_BACKGROUNDED");error.name="AbortError";throw error;
 }
 if(lifecycleSignal)lifecycleSignal.addEventListener("abort",cancel,{once:true});
 let timedOut=false;
 const timer=setTimeout(()=>{timedOut=true;controller.abort();},timeout);
 try{
  const res=await fetch(url,{cache:"no-store",credentials:"same-origin",signal:controller.signal,
   headers:{"Accept":"application/json"}});
  if(!res.ok)throw Error("HTTP "+res.status);
  const value=await res.json();
  if(!value||value.ok!==true)throw Error("服务响应无效");
  return value;
 }catch(error){
  // Don't show Android WebView's misleading "signal is aborted without reason".
  if(lifecycleSignal?.aborted){
   const expected=new Error("PAGE_BACKGROUNDED");expected.name="AbortError";throw expected;
  }
  if(timedOut)throw Error("请求超时，请检查网络");
  if(isExpectedCancellation(error))throw Error("网络请求被中断，请重新连接");
  throw error;
 }finally{
  clearTimeout(timer);
  if(lifecycleSignal)lifecycleSignal.removeEventListener("abort",cancel);
 }
}
// The ten-minute app is a CURRENT-STRATEGY ONLY view.
// Old signal files stay on the server for audit, but are never displayed or counted.
function eventVersion(r){
 return r?.strategyVersion||r?.decisionReviewVersion||r?.ruleChecks?.strategyVersion||null;
}
// Derive visible strategy names ONLY from the authenticated backend version
// used to filter the current signal history, never hard-code a V-number.
function eventStrategyLabel(version){
 const match=typeof version==="string"?version.match(/^EVENT10_[A-Z0-9_]+_V([0-9]+)_[0-9]{8}$/):null;
 return match?"V"+match[1]:"当前策略";
}

// Index quote originates in the live EVENT10 scan, not a historical signal lock/close.
function verifiedEventLiveQuote(status,now=Date.now()){
 const c=status?.lastCheck,v=Number(c?.liveIndexPrice);
 const t=Number(c?.referencePriceObservedAt),scan=Number(c?.checkedAt);
 const success=Number(status?.lastSuccessfulScanAt);
 if(!Number.isFinite(v)||v<=0||!Number.isFinite(t)||t<=0||
  !Number.isFinite(scan)||!Number.isFinite(success)||
  c?.status==="DATA_ERROR"||t>now+2000||scan>now+2000||
  now-t<0||now-t>40000||now-scan<0||now-scan>40000||
  now-success<0||now-success>40000)return {ready:false};
 return {ready:true,price:v,observedAt:t,ageSeconds:Math.round((now-t)/1000)};
}
function displayEventLiveQuote(status,connected){
 const q=connected?verifiedEventLiveQuote(status):{ready:false};
 const el=$("eQuoteState");
 if(el){el.className="quote-status"+(q.ready?"":" stale");el.textContent=q.ready?"● 报价有效":"● 报价未确认";}
 put("eLiveIndexPrice",q.ready?eventIndexPrice(q.price):"—");
 put("eQuoteFreshness",q.ready?"报价 "+q.ageSeconds+" 秒前 · 后台每12秒采样":
  connected?"价格过期或采样缺失 · 不展示旧价格":"实时连接中断 · 不展示旧价格");
 put("eQuoteTime",q.ready?"采集 "+stamp(q.observedAt):"—");
}
function serverEventModelIdentity(status){
 if(!status||typeof status.decisionReviewVersion!=="string")
  return {name:"实时模型待核验",patch:"服务器状态不可用，不显示猜测版本",correction:"等待服务端确认",raw:"—"};
 const version=status.decisionReviewVersion,base=eventStrategyLabel(version);
 const patch=typeof status.directionCalibrationPatch==="string"?status.directionCalibrationPatch:"";
 const id=/^(V[0-9]+R[0-9]+)_/.exec(patch)?.[1]||"";
 let correction="服务器未报告已核验的补丁说明，当前仅确认基础规则。";
 if(id==="V40R1")correction="V40R1：识别1小时低位及24小时区间位置，校准旧跌势中的反弹；若新鲜主动卖盘与盘口或指数K线一致看跌，则不反向。";
 if(id==="V40R2")correction="V40R2：保留V40R1；当已收盘3/5分钟同步走弱且EMA减速时校准已入围看涨方向；新鲜看涨盘口和主动成交共识可以否决。";
 return {name:base+(id?" + "+id:"（未报告补丁）"),
  patch:id?"补丁 "+id+" · 服务端确认 · 纯规则无AI":"基础策略已确认，补丁号未返回",
  correction:"AI独立主脑负责最终研究方向；规则版本 "+version+" 仅保留为对照。"+correction,
  raw:"规则基线："+version+" · AI Provider："+(status.aiBrain?.provider||"DeepSeek")+
   " · AI模型："+(status.aiBrain?.model||"待确认")};
}
function displayEventModelIdentity(status,connected){
 const d=serverEventModelIdentity(connected?status:null);
 put("eLiveModelName",d.name);
 put("eLiveModelPatch",d.patch);
 put("eModelCorrection",d.correction);
 put("eModelRawVersion",d.raw);
 put("eModelRunStatus",connected&&status?.configured===true?"运行中":"待核验");
}
function currentEventRecord(e){
 if(e?.active&&eventVersion(e.active)===EVENT10_FREQ_OPTIMIZED_VERSION)return e.active;
 return [e?.lastCheck,e?.lastSession]
  .filter(r=>r&&eventVersion(r)===EVENT10_FREQ_OPTIMIZED_VERSION)
  .sort((a,b)=>Number(b.checkedAt??b.openedAt??0)-Number(a.checkedAt??a.openedAt??0))[0]||null;
}
function mergeEventRecords(ledger){
 // Fail closed: a cached, old-version or missing ledger must never repopulate old rows.
 if(ledger?.version!==EVENT10_FREQ_OPTIMIZED_VERSION||!Array.isArray(ledger.records))return [];
 const rows=new Map();
 for(const r of ledger.records){
  if(!r||eventVersion(r)!==EVENT10_FREQ_OPTIMIZED_VERSION||
     !["UP","DOWN"].includes(r.direction)||!Number.isFinite(r.openedAt)||!r.id)continue;
  rows.set(r.id,r);
 }
 return Array.from(rows.values()).sort((a,b)=>b.openedAt-a.openedAt);
}
// Current-version ledger is durable on Alibaba; the WebView merely pages through it.
function mergeEventRecordPages(current,incoming){
 return mergeEventRecords({version:EVENT10_FREQ_OPTIMIZED_VERSION,
  records:[...(Array.isArray(current)?current:[]),...(Array.isArray(incoming)?incoming:[])]});
}
function eventHistoryFingerprint(records){
 return JSON.stringify(records.map(r=>[r.id,r.direction,r.openedAt,r.openPrice,
  r.closePrice,r.closeObservedAt,r.settlementStatus,r.proxyOutcome,r.proxyHit,r.expiresAt,
  r.eventTag,r.change3mPct,r.trigger,r.signalQuality]));
}
function drawEventHistory(){
 const viewport=$("eRecordScroll"),root=$("eRecords");
 if(!viewport||!root)return;
 const signature=eventHistoryFingerprint(state.eventRecords);
 if(signature!==state.eventHistorySignature){
  const oldTop=viewport.scrollTop,scrolled=oldTop>14;
  const first=scrolled?Array.from(root.children).find(el=>
   el.dataset?.eventId&&el.offsetTop+el.offsetHeight>oldTop):null;
  const id=first?.dataset?.eventId||null,gap=first?first.offsetTop-oldTop:0;
  renderRecords("eRecords",state.eventRecords);
  if(scrolled){
   const after=id?Array.from(root.children).find(el=>el.dataset?.eventId===id):null;
   viewport.scrollTop=after?Math.max(0,after.offsetTop-gap):oldTop;
  }else viewport.scrollTop=0;
  state.eventHistorySignature=signature;
 }
 const homeSignature=eventHistoryFingerprint(state.eventRecords.slice(0,2));
 if(homeSignature!==state.homeHistorySignature){
  renderRecords("eHomeRecords",state.eventRecords.slice(0,2));
  state.homeHistorySignature=homeSignature;
 }
 put("eHomeTotal",state.eventTotal);
 const recentSettled=state.eventRecords.filter(x=>typeof x.proxyHit==="boolean").slice(0,10);
 const lastTen=recentSettled.length?recentSettled.filter(x=>x.proxyHit===true).length+"/"+recentSettled.length:"—";
 put("eLastTen",lastTen);
 put("eLastTenDetail",lastTen);
 put("eTotal","新策略 "+state.eventTotal+" 条 · 已加载 "+state.eventRecords.length+" 条");
 let status;
 if(state.eventHistoryBusy)status="正在加载更多历史信号…";
 else if(state.eventHistoryError)status="加载遇到问题，请再向下滑动重试："+state.eventHistoryError;
 else if(state.eventTotal===0)status="暂无新版信号";
 else if(state.eventRecords.length>=state.eventTotal)status="已展示全部 "+state.eventTotal+" 条";
 else status="向下滑动加载更多 · 已加载 "+state.eventRecords.length+" / "+state.eventTotal+" 条";
 put("eRecordStatus",status);
}
function updateEventHistory(ledger){
 if(ledger?.version!==EVENT10_FREQ_OPTIMIZED_VERSION||!Array.isArray(ledger.records))
  return false;
 state.eventRecords=mergeEventRecordPages(state.eventRecords,ledger.records);
 state.lastEvent=state.eventRecords;
 const count=Number.isInteger(ledger.total)&&ledger.total>=0?ledger.total:0;
 state.eventTotal=Math.max(count,state.eventRecords.length);
 state.eventHistoryError=null;
 state.eventLedgerLastSyncAt=Date.now();
 state.eventLedgerSettledCount=Number.isInteger(ledger.stats?.proxySettled)?ledger.stats.proxySettled:null;
 drawEventHistory();
 return true;
}
async function loadMoreEventSignals(){
 if(state.eventHistoryBusy||document.hidden||
    state.eventRecords.length>=state.eventTotal||
    !$("panel-records").classList.contains("active"))return;
 state.eventHistoryBusy=true;
 state.eventHistoryError=null;
 drawEventHistory();
 try{
  // Small page overlap protects against new top-of-list signals shifting offsets.
  const offset=Math.max(0,state.eventRecords.length-3);
  const page=await api("/event10/api/signals?limit="+state.eventPageSize+"&offset="+offset,9500);
  if(page?.version!==EVENT10_FREQ_OPTIMIZED_VERSION||!Array.isArray(page.records))
   throw Error("返回的策略版本不匹配");
  const before=state.eventRecords.length;
  updateEventHistory(page);
  if(state.eventRecords.length===before&&state.eventTotal>before)
   state.eventHistoryError="未读到新增历史，检查网络后再试";
 }catch(e){state.eventHistoryError=String(e?.message||e).slice(0,110);}
 finally{state.eventHistoryBusy=false;drawEventHistory();}
}
function onEventHistoryScroll(){
 const v=$("eRecordScroll");
 if(v&&!state.eventHistoryBusy&&v.scrollHeight-v.scrollTop-v.clientHeight<170)
  void loadMoreEventSignals();
}
function event(e,ledger){
 if(e?.decisionReviewVersion!==EVENT10_FREQ_OPTIMIZED_VERSION)
  throw Error("十分钟服务尚未确认运行最新版信号策略，旧版统计不会显示");
 const currentLedger=ledger?.version===EVENT10_FREQ_OPTIMIZED_VERSION&&Array.isArray(ledger.records);
 // Live rule direction must NEVER be blocked by optional signal-history paging.
 // A missing/mismatched ledger is NOT a service outage; it must not repopulate old rows.
 const s=currentEventRecord(e);
 // The status fallback is safe only after verifying the server's strategy version.
 const stats=(currentLedger?ledger?.stats:e?.stats)||{};
 const records=currentLedger?mergeEventRecords(ledger):[];
 const active=!!e.active&&eventVersion(e.active)===EVENT10_FREQ_OPTIMIZED_VERSION;
 const strategyLabel=eventStrategyLabel(e.decisionReviewVersion);
 displayEventLiveQuote(e,state.eventOnline);
 displayEventModelIdentity(e,state.eventOnline);
 put("eStrategyTitle","当前策略表现 · "+strategyLabel);
 put("eStatsStrategy","只统计"+strategyLabel+"已发布的方向信号 · 非真实交易收益");
 put("tradeJournalStrategyNote","按北京时间统计最近30个有记录的日期；本机交易次数与"+strategyLabel+"信号胜率独立。");
 const ai=e.aiBrain||{},aiLatest=ai.latest||null,aiDirection=aiLatest?.direction;
 const ruleDirection=s?.direction==="UP"||s?.direction==="DOWN"?s.direction:null;
 const direction=aiLatest?(aiDirection==="UP"||aiDirection==="DOWN"?aiDirection:null):ruleDirection;
 put("eSignal",direction?dir(direction):aiLatest?"AI观望 WAIT":"等待AI主脑预测");
 $("eHero").dataset.direction=direction||"WAIT";
 put("ePhase",direction?strategyLabel+" 实时信号 · "+(s?.status||"方向已确认"):
   strategyLabel+" 实时信号 · "+(e.configured?"正在监控 BTC 行情":"服务未就绪"));
 const validDirections=stats.validDirections??stats.total??"—";
 put("eCounts",validDirections+" / "+(stats.proxySettled??"—"));
 const accuracy=pct(stats.proxyHits,stats.proxySettled);
 const servicePct=typeof stats.proxyAccuracyPct==="number"&&Number.isFinite(stats.proxyAccuracyPct)?stats.proxyAccuracyPct:null;
 const proxyDisplay=accuracy!=="—"?accuracy:(servicePct!==null?servicePct.toFixed(1)+"%":"—（新版暂无已核对样本）");
 put("eProxyAccuracy",proxyDisplay);
 put("eProxyAccuracyDetail",proxyDisplay);
 put("eHomeTotal",validDirections);
 const audit=e.scanDiagnostics?.lastHour;
 const produced=(audit?.strictSignals||0)+(audit?.standardSignals||0);
 put("eScanAudit",audit?"最近1小时检查 "+audit.checks+"次，产生方向信号 "+produced+"条，无信号 "+audit.noSignal+"次，数据异常 "+audit.dataErrors+"次。":"当前暂无扫描统计。");
 const lastScan=e.lastSuccessfulScanAt,elapsed=Number.isFinite(lastScan)?Math.round((Date.now()-lastScan)/1000):null;
 put("eFreshness",elapsed!==null&&elapsed>=0&&elapsed<=90?"最近有效行情扫描 "+elapsed+"秒前 · "+stamp(lastScan):"行情扫描新鲜度未确认；请检查后台连接");

 const liveRuleSummary=typeof e.scanDiagnostics?.note==="string"&&e.scanDiagnostics.note.length<300?
   e.scanDiagnostics.note:"基于当前生产策略的行情与入场点判断";
 const aiStats=ai.stats||{};
 put("eAiReview","独立AI主脑："+(ai.configured?"DeepSeek已配置":"DeepSeek凭据待确认")+"；AI预测与规则方向分开统计，规则仅作对照。规则引擎："+(ruleDirection||"本轮无方向")+"；公开指数代理核验非官方结算。");
 put("eAiBrainState",aiLatest?.status==="LOCKED"?"预测已锁定":aiLatest?.status||"等待预测");
 put("eAiBrainDirection",aiDirection==="UP"?"看涨 UP":aiDirection==="DOWN"?"看跌 DOWN":"观望 WAIT");
 $("eAiBrainDirection").className="v small "+(aiDirection==="UP"?"uptext":aiDirection==="DOWN"?"downtext":"warning");
 put("eAiBrainConfidence",Number.isFinite(aiLatest?.confidence)?(aiLatest.confidence*100).toFixed(1)+"%":"—");
 // AI lock reference price is immutable for this prediction; never substitute the live quote.
 const aiLockPrice=aiLatest?.referencePrice;
 const aiLockTime=aiLatest?.lockedAt??aiLatest?.createdAt;
 put("eAiBrainLockPrice",eventIndexPrice(aiLockPrice));
 put("eAiBrainLockTime",Number.isFinite(Number(aiLockTime))?stamp(Number(aiLockTime)):"—");
 put("eAiBrainLockSource",aiLatest?.referenceSource==="BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY"?
  "BTCUSDT公开指数参考价 · 非事件合约成交价":"价格来源待核验");
 put("eAiBrainAccuracy",typeof aiStats.accuracyPct==="number"?aiStats.accuracyPct.toFixed(1)+"%":"样本不足");
 put("eAiBrainSamples",(aiStats.decided??0)+" / "+(aiStats.coveragePct==null?"—":aiStats.coveragePct.toFixed(1)+"%"));
 put("eAiRuleAccuracy",typeof aiStats.ruleAccuracyPct==="number"?aiStats.ruleAccuracyPct.toFixed(1)+"%":"样本不足");
 put("eAiConflict",(aiStats.conflictSamples??0)+" / "+(typeof aiStats.conflictAiAccuracyPct==="number"?aiStats.conflictAiAccuracyPct.toFixed(1)+"%":"样本不足"));
 put("eAiBrainReason",aiLatest?.reason||"AI尚未完成独立预测。");
 put("eAiBrainEvidence",aiLatest?"规则方向："+(aiLatest.ruleDirection||ruleDirection||"无")+"；看涨依据："+(aiLatest.upCase||"—")+"；看跌依据："+(aiLatest.downCase||"—")+"；风险："+(aiLatest.risk||"—")+"；失效条件："+(aiLatest.invalidation||"—"):"AI预测尚未生成，当前不以规则方向冒充AI结论。");
 put("eReason",aiLatest?.reason||(s?.direction?(s?.reason||"规则方向已确认；AI主脑预测尚未完成。"):"等待AI主脑独立分析。"));
 pill("eStatus",e.configured===true?"good":"bad",active?"信号待核对":e.configured===true?(currentLedger?"已连接":"已连接·记录同步中"):"服务未就绪");
 if(currentLedger){
  updateEventHistory(ledger);
 }else if(state.eventRecords.length){
  // A status refresh must not replace valid history with a temporary warning.
  if(state.eventHistoryError)drawEventHistory();
 }else if(!state.eventLedgerOnline){
  put("eTotal","正在同步当前策略信号记录");
  put("eRecordStatus","等待记录同步；不会将连接不稳误判为无信号");
  $("eRecords").replaceChildren(node("div","mini","正在同步当前版本记录…"));
 }
 $("manualCheck").disabled=e.configured!==true||state.manualBusy;
}
function eventError(error){
 displayEventLiveQuote(null,false);
 displayEventModelIdentity(null,false);
 state.eventHistoryError="状态读取失败，已加载记录仍然保留";
 drawEventHistory();
 pill("eStatus","bad","暂不可用");
 for(const id of ["eSignal","ePhase","eCounts","eProxyAccuracy","eProxyAccuracyDetail","eHomeTotal","eLastTen","eLastTenDetail","eScanAudit","eFreshness","eAiReview"])put(id,"不可用");
 $("eHero").dataset.direction="WAIT";
 put("eReason","EVENT10状态读取失败："+String(error).slice(0,130)+"。请进入原信号控制台核实。");
 if(!state.eventRecords.length){
  put("eTotal","记录接口暂时不可用");
  put("eRecordStatus","数据未能读取，不能判断为空");
  $("eRecords").replaceChildren(node("div","mini","连接异常，稍后重试"));
 }
 $("manualCheck").disabled=true;
}
// Only EVENT10 status contributes to the App connection indicator.
function refreshConnectionBadge(){
 const partial=!state.eventOnline&&state.eventLedgerOnline;
 $("healthDot").className="dot "+(state.eventOnline?"up":partial?"":"down");
 put("healthText",state.eventOnline?"已连接":partial?"记录可用·实时重连":"连接异常");
 put("eMiniConnection",state.eventOnline?"● 已连接":partial?"● 记录可用·实时重连":"● 连接异常");
 const live=$("eConnectionDetail");
 if(live){
  const t=state.eventLastStatusAt;
  live.textContent=state.eventOnline?
   ("实时信号接口正常 · 最近成功 "+stamp(t)+(state.eventLedgerOnline?"":" · 历史接口稍后重试")):
   partial?"实时状态暂不可用，已核实的信号记录仍可查看；不代表实时信号":
   ("无法读取最新信号"+(state.eventLastError?"："+state.eventLastError:"")+"；不会将连接故障误判为无信号");
 }
}
function renderVerifiedLedgerFallback(ledger){
 const version=ledger?.version;
 if(ledger?.ok!==true||!Array.isArray(ledger.records)||
    typeof version!=="string"||!/^EVENT10_[A-Z0-9_]{8,100}$/.test(version))
   return false;
 if(version!==EVENT10_FREQ_OPTIMIZED_VERSION){
  EVENT10_FREQ_OPTIMIZED_VERSION=version;
  state.eventRecords=[];state.lastEvent=[];state.eventTotal=0;
  state.eventHistorySignature="";state.homeHistorySignature="";state.eventHistoryError=null;
 }
 const label=eventStrategyLabel(version),stats=ledger.stats||{};
 displayEventLiveQuote(null,false);
 displayEventModelIdentity(null,false);
 state.eventLedgerOnline=true;state.eventOnline=false;
 updateEventHistory(ledger);
 put("eStrategyTitle","当前策略表现 · "+label);
 put("eStatsStrategy","只统计"+label+"已发布的方向信号 · 非真实交易收益");
 put("eCounts",(stats.validDirections??stats.total??"—")+" / "+(stats.proxySettled??"—"));
 const accuracy=pct(stats.proxyHits,stats.proxySettled);
 const fallbackPct=typeof stats.proxyAccuracyPct==="number"?stats.proxyAccuracyPct.toFixed(1)+"%":"—";
 put("eProxyAccuracy",accuracy==="—"?fallbackPct:accuracy);
 put("eProxyAccuracyDetail",accuracy==="—"?fallbackPct:accuracy);
 put("eSignal","实时方向暂不可用");
 put("ePhase",label+" 已保存记录 · 实时状态重连中");
 put("eReason","实时状态接口暂不可用；仅显示该策略已保存记录，不代表当前入场方向。");
 put("eAiReview","信号来源：纯规则 "+label+" · 历史数据已核实；实时状态仍待恢复。");
 put("eScanAudit","实时扫描概况暂不可用，历史胜率仍可核对。");
 pill("eStatus","","仅历史记录可用");
 refreshConnectionBadge();
 return true;
}
// Cancel stale requests when Android suspends the page. This also unblocks
// the next foreground request instead of waiting for the old 9s/11s timeout.
function cancelEventRefresh(){
 state.eventEpoch++;
 if(state.eventFetchController)state.eventFetchController.abort();
 state.eventFetchController=null;
 state.eventRefreshBusy=false;
 state.busy=false;
}
function clearEventRetry(){
 if(state.eventRetryTimer!==null)clearTimeout(state.eventRetryTimer);
 state.eventRetryTimer=null;
 state.eventRetryDelayMs=1200;
}
// Avoid fetching full history every 3s when unchanged. A new signal or
// settlement still triggers immediate history synchronization.
function needsEventLedgerFetch(service,now=Date.now()){
 const stats=service?.stats||{};
 const total=stats.validDirections??stats.total;
 const settled=stats.proxySettled;
 return !state.eventLedgerOnline||now-state.eventLedgerLastSyncAt>=15000||
   (Number.isInteger(total)&&total!==state.eventTotal)||
   (Number.isInteger(settled)&&settled!==state.eventLedgerSettledCount);
}
function scheduleEventRetry(){
 if(document.hidden||state.eventRetryTimer!==null)return;
 const delay=state.eventRetryDelayMs;
 state.eventRetryDelayMs=Math.min(12000,Math.round(delay*1.8));
 state.eventRetryTimer=setTimeout(()=>{
  state.eventRetryTimer=null;
  if(!document.hidden)void refreshEvent10Only();
 },delay);
}
async function refreshEvent10Only(){
 if(state.eventRefreshBusy||document.hidden)return;
 const epoch=++state.eventEpoch;
 const controller=new AbortController();
 state.eventFetchController=controller;
 state.eventRefreshBusy=true;
 let service=null,serviceError=null;
 const outdated=()=>epoch!==state.eventEpoch||controller.signal.aborted||document.hidden;
 // First-load ledger fetch is independent of the larger live-status response.
 const earlyLedger=!state.eventLastStatus?
   api("/event10/api/signals?limit="+state.eventPageSize+"&offset=0",11000,controller.signal)
    .catch(()=>null):null;
 try{
  // Live status is primary; optional history must not block current signals.
  try{
   service=await api("/event10/api/status",9000,controller.signal);
   if(outdated())return;
   const version=service?.decisionReviewVersion;
   if(typeof version!=="string"||!/^EVENT10_[A-Z0-9_]{8,100}$/.test(version))
     throw Error("服务返回的策略版本无效");
   if(version!==EVENT10_FREQ_OPTIMIZED_VERSION){
    EVENT10_FREQ_OPTIMIZED_VERSION=version;
    state.eventRecords=[];state.lastEvent=[];state.eventTotal=0;
    state.eventHistorySignature="";state.homeHistorySignature="";state.eventHistoryError=null;
    state.eventLedgerOnline=false;
    state.eventLedgerLastSyncAt=0;state.eventLedgerSettledCount=null;
   }
   state.eventOnline=true;state.eventLastError=null;
   state.eventLastStatus=service;state.eventLastStatusAt=Date.now();
   event(service,null);
   refreshConnectionBadge();
   clearEventRetry();
  }catch(error){
   if(outdated())return; // Intentional Android backgrounding is not a disconnect.
   service=null;serviceError=String(error?.message||error).slice(0,105);
   state.eventOnline=false;state.eventLedgerOnline=false;
   state.eventLastError=serviceError;
   if(state.eventLastStatus?.decisionReviewVersion===EVENT10_FREQ_OPTIMIZED_VERSION){
    event(state.eventLastStatus,null);
    put("eReason","最新信号刷新未成功："+serviceError+"；正在重连。当前显示历史快照，不代表实时方向。");
    pill("eStatus","bad","重新连接中·历史快照");
   }else eventError(serviceError);
   refreshConnectionBadge();
   scheduleEventRetry();
  }
  if(outdated())return;
  if(!service){
   if(earlyLedger){
    const ledger=await earlyLedger;
    if(!outdated()&&ledger)renderVerifiedLedgerFallback(ledger);
   }
   return;
  }
  if(!needsEventLedgerFetch(service)){
   refreshConnectionBadge();
   return;
  }
  try{
   const ledger=earlyLedger?await earlyLedger:
     await api("/event10/api/signals?limit="+state.eventPageSize+"&offset=0",11000,controller.signal);
   if(outdated())return;
   if(!ledger)throw Error("信号记录接口请求失败");
   if(ledger?.version!==EVENT10_FREQ_OPTIMIZED_VERSION||!Array.isArray(ledger.records))
    throw Error("历史接口策略版本不一致");
   state.eventLedgerOnline=true;
   state.eventHistoryError=null;
   event(service,ledger);
  }catch(error){
   if(outdated())return;
   state.eventLedgerOnline=false;
   state.eventHistoryError="历史记录暂未同步："+String(error?.message||error).slice(0,100);
   drawEventHistory();
  }
  if(!outdated())refreshConnectionBadge();
 }finally{
  // An old aborted request must not unlock a NEW foreground refresh.
  if(epoch===state.eventEpoch){
   state.eventRefreshBusy=false;
   state.eventFetchController=null;
  }
 }
}
async function refresh(){
 if(state.busy||document.hidden)return;
 state.busy=true;
 try{await refreshEvent10Only();}
 finally{state.busy=false;}
}

/**
 * The APK is a stable shell. Public UI/JS is delivered via authenticated,
 * no-store HTTPS from Alibaba. Poll a release marker, never exchange APIs.
 * Only auto-activate on return to foreground; don't interrupt manual checks.
 */
async function checkHotUpdate(onReturn=false){
 try{
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),5000);
  let response;
  try{response=await fetch("/app/version.json",{cache:"no-store",credentials:"same-origin",
    headers:{"Accept":"application/json","Cache-Control":"no-cache"},signal:controller.signal});}
  finally{clearTimeout(timeout);}
  if(!response.ok)throw Error("HTTP "+response.status);
  const meta=await response.json();
  if(!meta||typeof meta.commit!=="string"||!/^[a-f0-9]{40}$/.test(meta.commit))throw Error("INVALID_VERSION");
  put("appBuildVersion","v"+APP_VERSION+" · "+APP_DEPLOY_SHA.slice(0,8));
  if(meta.commit===APP_DEPLOY_SHA){
   $("hotUpdateBanner").hidden=true;
   put("appUpdateState","已经是最新网页版本 · 无须更新APK");
   return;
  }
  // Never auto-reload on Android foreground resume: reloading while requests
  // are recovering is the main cause of aborted fetches and stale UI badges.
  // Still show an explicit hot-update button so new code can be applied safely.
  $("hotUpdateBanner").hidden=false;
  put("hotUpdateText","发现新版网页功能 · 点击刷新即可使用，不需要卸载或重装");
  put("appUpdateState","检测到新版本："+meta.commit.slice(0,8)+" · 等待应用");
 }catch(error){
  // An offline/version-service error must never hide trading signal data.
  put("appUpdateState","热更新检查暂不可用，现有页面继续运行");
 }
}

/* Native BTCUSDC perpetual paper panel. Real wallet is read-only; paper ledger is separate. */
let pRefreshBusy=false,pControlBusy=false,pLastSnapshot=null;
const pMoney=v=>typeof v==="number"&&Number.isFinite(v)?v.toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:4}):"—";
const pQty=v=>typeof v==="number"&&Number.isFinite(v)?v.toLocaleString("en-US",{maximumFractionDigits:8}):"—";
const pSafe=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const pTime=v=>v?new Date(typeof v==="number"?v*1000:v).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}):"—";
async function refreshPerpetualPanel(){
 if(pRefreshBusy||document.hidden)return;
 pRefreshBusy=true;
 try{
  const response=await fetch("/perpetual/status",{cache:"no-store",credentials:"same-origin",headers:{"Accept":"application/json"}});
  if(!response.ok)throw Error("HTTP "+response.status);
  const s=await response.json();pLastSnapshot=s;
  const wallet=s.futuresWallet||{},assets=wallet.assets||{},usdt=assets.USDT||{},usdc=assets.USDC||{};
  const total=(a,b)=>typeof a==="number"&&Number.isFinite(a)&&typeof b==="number"&&Number.isFinite(b)?pMoney(a+b)+" U":"—";
  put("pUsdtWallet",pMoney(usdt.walletBalance)+" USDT");
  put("pUsdcWallet",pMoney(usdc.walletBalance)+" USDC");
  put("pUsdtAvailable",pMoney(usdt.availableBalance)+" USDT");
  put("pUsdcAvailable",pMoney(usdc.availableBalance)+" USDC");
  put("pWalletTotal",total(usdt.walletBalance,usdc.walletBalance));
  put("pAvailableTotal",total(usdt.availableBalance,usdc.availableBalance));
  const walletUnconfigured=wallet.status==="unavailable"&&(s.preflight?.accountView==="credentials_not_configured"||s.preflight?.credentialNamesPresent===false);
  const walletLabels={ok:"账户已连接",stale:"余额数据已过期",refresh_failed:"读取失败·显示上次数据",exchange_restricted:"币安访问受限",unavailable:walletUnconfigured?"未配置只读API":"账户余额未取得"};
  pill("pWalletState",wallet.status==="ok"?"good":"bad",walletLabels[wallet.status]||"账户状态未知");
  put("pWalletTime",walletUnconfigured?"新服务器尚未配置币安合约账户只读 API Key/Secret；模拟仓不受影响。":
   (wallet.asOf?"更新时间："+pTime(wallet.asOf):"尚无账户余额时间戳")+" · U 本位合约账户 · 只读");
  const c=s.control||{},market=s.marketHealth||{};
  pill("pEngineState",s.workerRunning===true?"good":"bad",s.workerRunning===true?"模拟引擎运行中":"模拟引擎未运行");
  put("pPaperBalance",pMoney(s.simulatedBalance)+" USDC");
  const pnl=Number(s.simulatedPnL);
  put("pPaperPnl",(Number.isFinite(pnl)&&pnl>0?"+":"")+pMoney(pnl)+" USDC");
  $("pPaperPnl").className="v"+(pnl>0?" uptext":pnl<0?" downtext":"");
  put("pPaperWinrate",s.closedTrades?((Number(s.wins)||0)*100/Number(s.closedTrades)).toFixed(1)+"%":"—");
  put("pPaperFree",pMoney(s.paperFreeMargin)+" USDC");
  put("pPaperWins",(s.closedTrades??0)+" / "+(s.wins??0));
  put("pPaperStart",pMoney(s.startingBalance)+" USDC（独立模拟本金）");
  put("pEntryState",c.emergency_stop?"紧急锁定":c.entry_enabled?"自动模拟开仓已开启":"已暂停新开仓");
   const controlReady=typeof c.entry_enabled==="boolean"&&typeof c.emergency_stop==="boolean";
   put("pControlMessage",!controlReady?"控制状态未返回，暂不可操作":
    c.emergency_stop?"紧急停止已锁定；需要服务器人工解除":
    c.entry_enabled?"控制连接正常 · 自动模拟开仓已开启":"控制连接正常 · 已暂停新开仓");
  const btcQuote=(s.latestPrices?.symbols||{}).BTCUSDC||{};
  put("pBtcMark",btcQuote.price?("$"+pMoney(btcQuote.price)+(btcQuote.stale?" · 已过期":" · 实时")):"暂无有效报价");
  put("pRiskPercent",pMoney(s.riskPerTradePercent)+"%（当前本金，"+pMoney(s.riskBudgetUSDC)+" USDC）");
  put("pLossStreak",(s.consecutiveStopLosses??0)+" / 2 单；"+(s.dailyEntryHalt?"今日停止新开仓":"未触发日内停止"));
  put("pEngineError",s.workerError||((market.status&&market.status!=="market_data_received")?"行情状态："+market.status:""));
  put("pPositionCount",(s.positionDetails||[]).length+" 笔");
  const positions=s.positionDetails||[];
  $("pPositions").replaceChildren();
  if(!positions.length){
   const empty=document.createElement("div");empty.className="mini";
   empty.textContent=(s.positions||[]).length?"模拟仓数据不完整，暂不展示估算盈亏":"当前没有模拟持仓，等待策略信号";
   $("pPositions").append(empty);
  }else{
   for(const p of positions){
    const side=p.side==="BUY"?"做多":"做空",profit=p.estimatedNetPnl;
    const item=document.createElement("div");item.className="record";
    const head=document.createElement("div");head.className="record-head";
    const title=document.createElement("b");title.className=p.side==="BUY"?"uptext":"downtext";title.textContent=(p.symbol||"BTCUSDC")+" · "+side;
    const lev=document.createElement("span");lev.className="pill";lev.textContent=(p.leverage||c.leverage||30)+"x · 模拟仓";
    head.append(title,lev);item.append(head);
    const grid=document.createElement("div");grid.className="record-signal-grid";
    for(const [label,value] of [
      ["模拟开仓价",p.entryPrice],["当前标记价",p.markPrice],["止盈价",p.takeProfitPrice],
      ["止损价",p.stopPrice],["持仓数量",p.quantity],["浮动净盈亏",profit]
    ]){
     const block=document.createElement("div");block.className="record-price-block";
     const l=document.createElement("div");l.className="record-price-label";l.textContent=label;
     const v=document.createElement("div");v.className="record-price-value";
     v.textContent=label==="持仓数量"?pQty(value):label==="浮动净盈亏"?(value===null?"行情过期":(value>0?"+":"")+pMoney(value)+" "+(p.marginAsset||"USDC")):pMoney(value);
     if(label==="浮动净盈亏"&&typeof value==="number")v.classList.add(value>0?"uptext":value<0?"downtext":"");
     block.append(l,v);grid.append(block);
    }
    item.append(grid);
    const note=document.createElement("div");note.className="record-note";
    note.textContent="开仓时间："+pTime(p.openAt)+" · "+(p.markPriceStale?"行情已过期":"标记价格更新正常")+" · 全仓 Cross";
    item.append(note);$("pPositions").append(item);
   }
  }
  const trades=s.lastTrades||[];$("pTrades").replaceChildren();
  if(!trades.length){const e=document.createElement("div");e.className="mini";e.textContent="暂无已平仓模拟交易";$("pTrades").append(e);}
  else for(const t of trades.slice().reverse()){
   const row=document.createElement("div");row.className="record";
   const head=document.createElement("div");head.className="record-head";
   const name=document.createElement("b");name.textContent=(t.symbol||"BTCUSDC")+" · "+(t.side==="BUY"?"做多":t.side==="SELL"?"做空":"");
   const net=document.createElement("b");net.className=Number(t.net)>0?"uptext":Number(t.net)<0?"downtext":"";
   net.textContent=(Number(t.net)>0?"+":"")+pMoney(t.net)+" "+(t.marginAsset||"USDC");
   head.append(name,net);row.append(head);
   const note=document.createElement("div");note.className="record-note";note.textContent=pTime(t.at)+" · "+(t.reason==="STOP"?"止损平仓":t.reason==="TAKE_PROFIT"?"止盈平仓":t.reason||"模拟平仓");
   row.append(note);$("pTrades").append(row);
  }
  const marketText={market_data_received:"行情正常",market_data_stale:"行情超时",waiting_first_market_data:"等待行情",exchange_restricted:"币安访问受限",request_failed:"行情请求失败",engine_stopped:"行情任务停止"};
  if(market.status&&market.status!=="market_data_received")put("pEngineError",(s.workerError||"")+" "+(marketText[market.status]||market.status));
  $("pPause").disabled=pControlBusy||!controlReady||!c.entry_enabled||c.emergency_stop;
  $("pResume").disabled=pControlBusy||!controlReady||c.entry_enabled||c.emergency_stop;
  $("pEmergency").disabled=pControlBusy||!controlReady||c.emergency_stop;
 }catch(error){
  pill("pWalletState","bad","连接失败");
  put("pWalletTime","永续服务暂时无法读取："+String(error.message||error));
  pill("pEngineState","bad","服务连接失败");
   put("pControlMessage","控制状态读取失败，检查网络或服务连接");
   for(const id of ["pPause","pResume","pEmergency"])$(id).disabled=true;
 }finally{pRefreshBusy=false;}
}
async function perpetualAction(action){
 if(pControlBusy)return;
 pControlBusy=true;
 for(const id of ["pPause","pResume","pEmergency"])$(id).disabled=true;
 put("pControlMessage","正在提交控制指令…");
 try{
  const response=await fetch("/perpetual/api/control",{method:"POST",credentials:"same-origin",cache:"no-store",
   headers:{"Content-Type":"application/json","X-ZL-Control":"v1","Accept":"application/json"},
   body:JSON.stringify({action})});
  const data=await response.json();
  if(!response.ok||data.ok!==true)throw Error(data.error||"HTTP "+response.status);
  put("pControlMessage",action==="pause"?"已暂停新开仓；已有模拟仓继续按止盈止损管理":
   action==="resume"?"已恢复自动模拟开仓":"已紧急锁定新开仓；已有模拟仓仍按原止盈止损管理");
 }catch(error){put("pControlMessage","操作未成功："+String(error.message||error));}
 finally{pControlBusy=false;await refreshPerpetualPanel();}
}

function navigate(page){
 for(const el of document.querySelectorAll(".section-panel"))el.classList.toggle("active",el.id==="panel-"+page);
 for(const el of document.querySelectorAll(".tab"))el.classList.toggle("selected",el.dataset.go===page);
 if(page==="records")void loadMoreEventSignals();
 if(page==="perpetual")void refreshPerpetualPanel();
 if(page==="stats"||page==="event10")refreshTradeJournal();
 history.replaceState(null,"","#"+page);
 window.scrollTo({top:0,behavior:"instant"});
}
// Native Android background poller alone owns alarm-direction inversion.
// Use only a boolean bridge, never persist an imitation toggle in the web PWA.
function configureReverseAlertSetting(){
 const toggle=$("reverseAlertToggle");
 const status=$("reverseAlertState");
 if(!toggle||!status)return;
 const bridge=window.HaipaiAlertPrefs;
 if(!bridge||typeof bridge.getReverseAlertsEnabled!=="function"||
    typeof bridge.setReverseAlertsEnabled!=="function"){
  toggle.checked=false;
  toggle.disabled=true;
  status.textContent="当前网页环境不支持原生信号反向提醒。请安装海派事件合约 v1.3.5 或更新安卓安装包。";
  return;
 }
 try{
  toggle.checked=Boolean(bridge.getReverseAlertsEnabled());
  toggle.disabled=false;
  status.textContent=toggle.checked?
   "已开启：仅手机通知和悬浮弹窗反向；原始规则信号与胜率不变。":
   "已关闭：手机提醒原始规则方向。";
 }catch(error){
  toggle.checked=false;
  toggle.disabled=true;
  status.textContent="本机开关读取失败，未修改原始信号。";
  return;
 }
 toggle.addEventListener("change",()=>{
  const previous=!toggle.checked;
  const next=toggle.checked;
  try{
   if(bridge.setReverseAlertsEnabled(next)!==true)throw Error("保存失败");
   toggle.checked=Boolean(bridge.getReverseAlertsEnabled());
   if(toggle.checked!==next)throw Error("保存验证失败");
   status.textContent=next?
    "反向提醒已开启：UP提醒DOWN，DOWN提醒UP（只影响之后的新提醒）。":
    "反向提醒已关闭：后续提醒与模型方向相同。";
  }catch(error){
   toggle.checked=previous;
   status.textContent="保存本机提醒设置失败，请重试；模型信号没有改变。";
  }
 });
}

// User-declared actual trade tally, kept in native Android preferences.
// Never infer completed trades from strategy signals or send trades to the server.
let tradeActionBusy=false;
function realTradeBridge(){
 const bridge=window.HaipaiRealTrades;
 return bridge&&typeof bridge.getSnapshot==="function"&&
  typeof bridge.confirmRealTrade==="function"&&typeof bridge.undoLastToday==="function"
  ?bridge:null;
}
function tradeNotice(text){put("tradeJournalNotice",text);}
function applyTradeJournal(data,notice=""){
 if(!data||data.ok!==true||!/^\d{4}-\d{2}-\d{2}$/.test(data.date)||
    !Number.isSafeInteger(data.count)||data.count<0)throw Error("INVALID_TRADE_JOURNAL");
 put("tradeTodayDate","北京时间 "+data.date);
 put("tradeTodayCount",String(data.count));
 put("tradeLimitState",data.count>=10?"已达每天10单目标上限":"目标≤10单/天");
 const add=$("tradeRecordButton"),undo=$("tradeUndoButton");
 add.disabled=tradeActionBusy;
 undo.disabled=tradeActionBusy||!data.canUndo;
 tradeNotice(notice||(data.count>=10?
  "已登记 "+data.count+" 单 · 建议今天停止交易":"已登记 "+data.count+" 单 · 本机保存"));
 const history=$("tradeHistoryList");
 history.replaceChildren();
 for(const entry of (Array.isArray(data.history)?data.history:[])){
  if(!entry||typeof entry.date!=="string"||!Number.isSafeInteger(entry.count))continue;
  const row=node("div","trade-history-row");
  row.append(node("span","",entry.date),node("strong","",entry.count+" 单"));
  history.append(row);
 }
 if(!history.childNodes.length)history.append(node("div","mini","暂无手动交易记录"));
}
function refreshTradeJournal(){
 if(tradeActionBusy)return;
 const bridge=realTradeBridge();
 if(!bridge){
  $("tradeRecordButton").disabled=true;
  $("tradeUndoButton").disabled=true;
  put("tradeTodayCount","—");
  tradeNotice("仅正式安卓 App 支持本机记录，请升级安装包");
  put("tradeHistoryList","当前浏览器不支持手机本地交易计数");
  return;
 }
 try{applyTradeJournal(JSON.parse(bridge.getSnapshot()));}
 catch(error){
  $("tradeRecordButton").disabled=true;
  $("tradeUndoButton").disabled=true;
  tradeNotice("本机记录读取失败，已停止登记，请检查 App");
 }
}
function doTradeJournalAction(action){
 const bridge=realTradeBridge();
 if(tradeActionBusy||!bridge)return;
 tradeActionBusy=true;
 $("tradeRecordButton").disabled=true;
 $("tradeUndoButton").disabled=true;
 try{
  const reply=JSON.parse(action==="add"?bridge.confirmRealTrade():bridge.undoLastToday());
  if(reply?.ok!==true){
   const messages={DUPLICATE_TAP:"已忽略短时间重复点击，次数未增加",
    NOTHING_TO_UNDO:"今天没有可撤销的登记",SAVE_FAILED:"保存失败，未确认计数",
    UNDO_FAILED:"撤销失败，请核对计数"};
   const message=messages[reply?.error]||"登记未成功，请核对后重试";
   tradeActionBusy=false;
   refreshTradeJournal();
   tradeNotice(message);
   return;
  }
  tradeActionBusy=false;
  applyTradeJournal(reply,action==="add"?"登记成功 · 今日第 "+reply.count+" 单":
   "已撤销最后一笔 · 今日 "+reply.count+" 单");
 }catch(error){
  tradeActionBusy=false;
  refreshTradeJournal();
  tradeNotice("操作未确认，请核对计数，勿连续点击");
 }
}
$("tradeRecordButton").addEventListener("click",()=>doTradeJournalAction("add"));
$("tradeUndoButton").addEventListener("click",()=>doTradeJournalAction("undo"));
refreshTradeJournal();

for(const btn of document.querySelectorAll("[data-go]"))btn.addEventListener("click",()=>navigate(btn.dataset.go));
configureReverseAlertSetting();
$("refresh").addEventListener("click",()=>void refresh());
 $("pPause").addEventListener("click",()=>void perpetualAction("pause"));
 $("pResume").addEventListener("click",()=>void perpetualAction("resume"));
 $("pEmergency").addEventListener("click",()=>{if(confirm("确认紧急停止新开仓？已有模拟仓仍按止盈止损规则管理。"))void perpetualAction("emergency_stop");});
$("eRecordScroll").addEventListener("scroll",onEventHistoryScroll,{passive:true});
$("hotUpdateButton").addEventListener("click",()=>window.location.reload());
$("manualCheck").addEventListener("click",async()=>{
 if(state.manualBusy)return;
 state.manualBusy=true;$("manualCheck").disabled=true;
 const result=$("manualResult");
 result.hidden=false;result.textContent="正在获取行情并检查现有规则条件，符合条件立即给出方向（不调用AI）。";
 try{
  const requestId=crypto.randomUUID();
  const controller=new AbortController();
  const timer=setTimeout(()=>controller.abort(),90000);
  let res;
  try{
   res=await fetch("/event10/api/start",{method:"POST",credentials:"same-origin",
    cache:"no-store",headers:{"X-Event10-Action":"manual-open","X-Event10-Request-Id":requestId,
    "Accept":"application/json"},signal:controller.signal});
  }finally{clearTimeout(timer);}
  const data=await res.json();
  if(!res.ok||data.ok!==true)throw Error(data.error||"HTTP "+res.status);
  result.textContent=data.session?.direction==="UP"?"规则判断完成：看涨 UP。":data.session?.direction==="DOWN"?"规则判断完成：看跌 DOWN。":"规则检查结束：当前条件不满足，未产生信号。";
  await refreshEvent10Only();
 }catch(err){
  result.textContent="检测未确认："+String(err).slice(0,180)+"。请先核实当前状态，避免重复点击。";
 }finally{state.manualBusy=false;$("manualCheck").disabled=false;}
});
// Android reliably calls the native entrypoint onResume; browsers also fire
// visibilitychange/pageshow/focus. Debounce duplicate foreground notifications.
function foregroundResume(source="foreground"){
 if(document.hidden)return;
 const now=Date.now();
 if(now-state.eventLastResumeAt<1000)return;
 // Multiple focus/pageshow events must not abort an already-healthy request.
 if(state.eventLifecycle!=="background"&&source!=="native-onResume"&&
    state.eventRefreshBusy&&state.eventLastStatusAt&&now-state.eventLastStatusAt<30000)return;
 state.eventLastResumeAt=now;
 state.eventLifecycle=source;
 refreshTradeJournal();
 cancelEventRefresh();
 clearEventRetry();
 pill("eStatus","",state.eventLastStatus?"正在恢复实时连接":"正在连接信号服务");
 put("eConnectionDetail","已返回应用，正在重新同步最新信号…");
 void refreshEvent10Only();
 void checkHotUpdate(true);
}
window.ZLForegroundResume=foregroundResume;
document.addEventListener("visibilitychange",()=>{
 if(document.hidden){
  state.eventLifecycle="background";
  cancelEventRefresh();
  clearEventRetry();
 }else foregroundResume("visibility");
});
window.addEventListener("pageshow",event=>{
 if(event.persisted)foregroundResume("pageshow");
});
window.addEventListener("focus",()=>foregroundResume("focus"));
window.addEventListener("online",()=>foregroundResume("network-online"));
const initial=location.hash.replace("#","");
navigate(["event10","stats","records","more"].includes(initial)?initial:"event10");
void refresh();
void checkHotUpdate();
setInterval(()=>void refresh(),10000);
// Beijing midnight resets only local manual trade counters; the strategy version comes from the live EVENT10 status.
setInterval(()=>{if(!document.hidden)refreshTradeJournal();},60000);
// On the 10-minute screen, show server-confirmed signals in around 3s while visible.
// Native Android notification service works independently when this page is hidden.
setInterval(()=>{if(location.hash==="#event10")void refreshEvent10Only();},3000);
 setInterval(()=>{if(location.hash==="#perpetual")void refreshPerpetualPanel();},5000);
setInterval(()=>{if(!document.hidden)void checkHotUpdate();},60000);
if("serviceWorker" in navigator)window.addEventListener("load",()=>navigator.serviceWorker.register("/app/sw.js",{scope:"/app/"}).catch(()=>{}));
