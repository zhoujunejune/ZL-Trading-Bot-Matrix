/* Haipai BTCUSDC app — browser-only client; no exchange credentials or direct order calls. */
"use strict";
const APP_DEPLOY_SHA="__ZL_APP_RELEASE_SHA__"; // Replaced with immutable commit SHA at Alibaba deployment.
const APP_VERSION="1.11.2"; // PWA application version; strategy version is supplied by the backend.
const FUTURES_V4_3_STRATEGY_VERSION="BTCUSDC_SCALP_V4_3_SHORT_TERM_TREND_PRIORITY_DUAL_SIDE_15M_5M_1M_AUX_TP_PCT_FLOOR";
const FUTURES_V4_2_STRATEGY_VERSION="BTCUSDC_SCALP_V4_2_TREND_PRIORITY_DUAL_SIDE_15M_5M_1M_AUX_TP_PCT_FLOOR";
const FUTURES_V4_STRATEGY_VERSION="BTCUSDC_SCALP_V4_DUAL_SIDE_15M_5M_TREND_REVERSAL_BREAKOUT_TP_PCT_FLOOR";
const $=id=>document.getElementById(id);
const state={busy:false,manualBusy:false,lastEvent:[],eventRecords:[],eventTotal:0,eventPageSize:25,eventHistoryBusy:false,eventHistorySignature:'',aiHistorySignature:'',event10AiHistorySignature:'',homeHistorySignature:'',eventHistoryError:null,eventRefreshBusy:false,eventOnline:false,eventLedgerOnline:false,eventLedgerLastSyncAt:0,eventLedgerSettledCount:null,eventLastStatus:null,eventLastStatusAt:null,eventLastError:null,eventEpoch:0,eventFetchController:null,eventRetryTimer:null,eventRetryDelayMs:1200,eventLastResumeAt:0,eventLifecycle:"foreground"};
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
  correction,raw:"基础版本："+version+" · 补丁："+(patch||"未报告")+
   " · 模型："+(status.providerModel||"未报告")};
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
function renderStableEventAiHistory(rootId,items,signatureField){
 const root=$(rootId);if(!root)return;
 const history=Array.isArray(items)?items:[];
 const signature=JSON.stringify(history.map(item=>[
  item.id??item.createdAt,item.direction,item.confidence,item.createdAt,item.expiresAt,
  item.referencePrice,item.status,item.reason,item.upCase,item.downCase,
  item.decisiveEvidence,item.risk,item.invalidation,item.regime,
  item.memoryCaseCount,item.similarCaseCount,
  item.outcome?.correct,item.outcome?.actual,item.outcome?.changePct,item.outcome?.observedAt
 ]));
 // EVENT10 status polls every 3s. Keep the current details nodes untouched if data did not change.
 if(signature===state[signatureField])return;
 const openIds=new Set(Array.from(root.querySelectorAll("details[data-ai-id][open]")).map(el=>el.dataset.aiId));
 const beforeY=window.scrollY||0;
 let anchorId=null,anchorTop=0;
 for(const card of root.querySelectorAll(".record[data-ai-id]")){
  const rect=card.getBoundingClientRect();
  if(rect.bottom>150&&rect.top<window.innerHeight-120){anchorId=card.dataset.aiId;anchorTop=rect.top;break;}
 }
 root.replaceChildren();
 if(!history.length)root.append(node("div","mini","尚无AI预测历史记录。"));
 for(const item of history){
  const id=String(item.id??item.createdAt),row=node("div","record");row.dataset.aiId=id;
  row.append(node("strong","record-title",stamp(item.createdAt)+" · "+dir(item.direction)+" · 置信度 "+
   (Number.isFinite(item.confidence)?(item.confidence*100).toFixed(1)+"%":"—")));
  const outcome=item.outcome;
  const result=outcome?(outcome.correct===true?"代理核验命中":outcome.correct===false?"代理核验未命中":"WAIT不计方向"):"等待10分钟代理核验";
  row.append(node("div","record-note","预测窗口："+stamp(item.createdAt)+" — "+stamp(item.expiresAt)+
   " · 参考价 "+(Number.isFinite(item.referencePrice)?Number(item.referencePrice).toLocaleString("en-US",{maximumFractionDigits:2})+" USDT":"—")));
  row.append(node("div","record-note","结果："+result+(outcome?" · "+outcome.actual+" · 变化 "+outcome.changePct+"%":"")+
   " · 状态 "+(item.status||"—")));
  const details=document.createElement("details"),summary=node("summary","","查看本轮完整分析");
  details.dataset.aiId=id;details.open=openIds.has(id);
  const body=node("div","mini ai-history-detail","");
  body.textContent="分析理由："+(item.reason||"—")+"\n看涨依据："+(item.upCase||"—")+
   "\n看跌依据："+(item.downCase||"—")+"\n决定性证据："+(item.decisiveEvidence||"—")+
   "\n风险："+(item.risk||"—")+"\n失效条件："+(item.invalidation||"—")+
   "\n市场环境："+(item.regime||"UNKNOWN")+" · 近期记忆 "+(item.memoryCaseCount??0)+
   " 条 · 相似案例 "+(item.similarCaseCount??0);
  details.append(summary,body);row.append(details);root.append(row);
 }
 state[signatureField]=signature;
 const restore=()=>{
  if(anchorId){
   const anchor=Array.from(root.querySelectorAll(".record[data-ai-id]")).find(el=>el.dataset.aiId===anchorId);
   if(anchor){const delta=anchor.getBoundingClientRect().top-anchorTop;
    window.scrollTo({top:Math.max(0,(window.scrollY||0)+delta),behavior:"instant"});return;}
  }
  window.scrollTo({top:beforeY,behavior:"instant"});
 };
 if(typeof requestAnimationFrame==="function")requestAnimationFrame(restore);else restore();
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
 const direction=aiLatest?(aiDirection==="UP"||aiDirection==="DOWN"?aiDirection:null):null;
 put("eSignal",direction?dir(direction):aiLatest?"AI观望 WAIT":"等待AI主脑预测");
 $("eHero").dataset.direction=direction||"WAIT";
 put("ePhase",direction?strategyLabel+" AI独立方向 · "+(aiLatest?.status||"方向已确认"):
   strategyLabel+" AI主脑 · "+(ai.configured?"等待独立预测":"DeepSeek凭据待确认"));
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
 put("eAiReview","独立AI主脑："+(ai.configured?"DeepSeek已配置":"DeepSeek凭据待确认")+"；AI方向独立输出，规则方向仅作对照："+(ruleDirection||"本轮无规则方向")+"；规则摘要："+liveRuleSummary+"；代理核验非官方结算。");
 put("eAiBrainState",aiLatest?.status==="LOCKED"?"预测已锁定":aiLatest?.status||"等待预测");
 put("eAiBrainDirection",aiDirection==="UP"?"看涨 UP":aiDirection==="DOWN"?"看跌 DOWN":"观望 WAIT");
 $("eAiBrainDirection").className="v small "+(aiDirection==="UP"?"uptext":aiDirection==="DOWN"?"downtext":"warning");
 put("eAiBrainConfidence",Number.isFinite(aiLatest?.confidence)?(aiLatest.confidence*100).toFixed(1)+"%":"—");
 put("eAiBrainAccuracy",typeof aiStats.accuracyPct==="number"?aiStats.accuracyPct.toFixed(1)+"%":"样本不足");
 put("eAiBrainSamples",(aiStats.decided??0)+" / "+(aiStats.coveragePct==null?"—":aiStats.coveragePct.toFixed(1)+"%"));
 put("eAiRuleAccuracy",typeof aiStats.ruleAccuracyPct==="number"?aiStats.ruleAccuracyPct.toFixed(1)+"%":"样本不足");
 put("eAiConflict",(aiStats.conflictSamples??0)+" / "+(typeof aiStats.conflictAiAccuracyPct==="number"?aiStats.conflictAiAccuracyPct.toFixed(1)+"%":"样本不足"));
 put("eAiBrainTime",aiLatest?stamp(aiLatest.createdAt):"尚未完成预测");
 put("eAiBrainWindow",aiLatest?stamp(aiLatest.createdAt)+" — "+stamp(aiLatest.expiresAt)+" · "+(Number.isFinite(aiLatest.referencePrice)?Number(aiLatest.referencePrice).toLocaleString("en-US",{maximumFractionDigits:2})+" USDT":"参考价缺失"):"—");
 const rolling=aiStats.rolling||{},fmtMetric=x=>x&&Number.isFinite(x.accuracyPct)?x.accuracyPct.toFixed(1)+"%（"+x.decided+"轮）":"样本不足";
 put("eAiOverallAccuracy",fmtMetric({accuracyPct:aiStats.accuracyPct,decided:aiStats.decided}));
 put("eAiSettledCount",(aiStats.settled??0)+" / "+(aiStats.decided??0));
 put("eAiCoverage",typeof aiStats.coveragePct==="number"?aiStats.coveragePct.toFixed(1)+"%":"—");
 put("eAiUpAccuracy",fmtMetric(aiStats.byDirection?.UP));
 put("eAiDownAccuracy",fmtMetric(aiStats.byDirection?.DOWN));
 put("eAiRollingAccuracy","20轮 "+fmtMetric(rolling["20"])+" · 50轮 "+fmtMetric(rolling["50"])+" · 100轮 "+fmtMetric(rolling["100"]));
 const calibration=Array.isArray(aiStats.confidenceBuckets)?aiStats.confidenceBuckets:[];
 put("eAiCalibration",calibration.length?"置信度区间： "+calibration.map(x=>x.label+"% "+(x.accuracyPct==null?"样本不足":x.accuracyPct.toFixed(1)+"%")+" / "+x.samples+"轮").join("；"):"置信度校准样本尚未生成。");
 const regimes=aiStats.byRegime||{};
 put("eAiRegimeStats","市场环境： "+(Object.keys(regimes).length?Object.entries(regimes).map(([k,v])=>k+" "+fmtMetric(v)).join("；"):"样本不足"));
 const memory=ai.memory||{};
 put("eAiJournalRecords",Number.isFinite(memory.journalRecords)?memory.journalRecords+" 条"+(Number.isFinite(memory.journalBytes)?" · "+(memory.journalBytes/1024).toFixed(1)+" KB":""):"—");
 put("eAiSettledMemory",Number.isFinite(memory.settledCases)?memory.settledCases+" 条":"—");
 put("eAiMemoryUsed",(memory.lastPredictionMemoryCases??0)+" 条近期案例 / "+(memory.lastPredictionSimilarCases??0)+" 条相似案例");
 put("eAiMemoryWrite",memory.lastWriteAt?stamp(memory.lastWriteAt):"尚无写入时间");
 put("eAiPendingSettlement",Number.isFinite(memory.pendingSettlementCount)?String(memory.pendingSettlementCount):"—");
 const review=aiStats.learningReview||{},recommendations=Array.isArray(review.recommendations)?review.recommendations:[];
 put("eAiLearningReview",recommendations.length?recommendations.map(x=>x.priority+" · "+x.message).join("；"):"暂无复盘建议；样本积累中。");
 renderStableEventAiHistory("eAiHistoryList",ai.history,"aiHistorySignature");
 put("eAiBrainReason",aiLatest?.reason||"AI尚未完成独立预测。");
 put("eAiBrainEvidence",aiLatest?"本轮规则方向："+(ruleDirection||"无")+"；AI看涨依据："+(aiLatest.upCase||"—")+"；AI看跌依据："+(aiLatest.downCase||"—")+"；决定性证据："+(aiLatest.decisiveEvidence||"—")+"；风险："+(aiLatest.risk||"—")+"；失效条件："+(aiLatest.invalidation||"—"):"AI预测尚未生成，当前不以规则方向冒充AI结论。");
 put("eReason",aiLatest?.reason||(ruleDirection?(s?.reason||"规则方向已发布；AI独立预测尚未完成。"):"等待AI主脑独立分析。"));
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
 put("eAiBrainState","状态读取失败");
 put("eAiBrainDirection","—");
 put("eAiBrainConfidence","—");
 put("eAiBrainReason","无法读取事件合约AI实时状态，请等待重连。");
 put("eAiBrainEvidence","当前没有可核验的实时AI结果。");
 for(const id of ["eAiBrainTime","eAiBrainWindow","eAiOverallAccuracy","eAiSettledCount","eAiCoverage","eAiUpAccuracy","eAiDownAccuracy","eAiRollingAccuracy","eAiCalibration","eAiRegimeStats","eAiJournalRecords","eAiSettledMemory","eAiMemoryUsed","eAiMemoryWrite","eAiPendingSettlement","eAiLearningReview"])put(id,"暂不可用");
 $("eHero").dataset.direction="WAIT";
 put("eReason","EVENT10状态读取失败："+String(error).slice(0,130)+"。请进入原信号控制台核实。");
 if(!state.eventRecords.length){
  put("eTotal","记录接口暂时不可用");
  put("eRecordStatus","数据未能读取，不能判断为空");
  $("eRecords").replaceChildren(node("div","mini","连接异常，稍后重试"));
 }
 $("manualCheck").disabled=true;
}
// The global badge follows the active panel: EVENT10 on signal screens,
// and the read-only BTCUSDC futures status endpoint on the futures screen.
let futuresConnectionOnline=false;
function refreshConnectionBadge(){
 const futuresActive=location.hash==="#futures";
 const connected=futuresActive?futuresConnectionOnline:state.eventOnline;
 const partial=!futuresActive&&!state.eventOnline&&state.eventLedgerOnline;
 $("healthDot").className="dot "+(connected?"up":partial?"":"down");
 put("healthText",connected?"已连接":partial?"记录可用·实时重连":"连接异常");
 put("eMiniConnection",state.eventOnline?"● 已连接":state.eventLedgerOnline?"● 记录可用·实时重连":"● 连接异常");
 const live=$("eConnectionDetail");
 if(live){
  const t=state.eventLastStatusAt;
  live.textContent=state.eventOnline?
   ("实时信号接口正常 · 最近成功 "+stamp(t)+(state.eventLedgerOnline?"":" · 历史接口稍后重试")):
   state.eventLedgerOnline?"实时状态暂不可用，已核实的信号记录仍可查看；不代表实时信号":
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
// BTCUSDC futures module. It talks only to the isolated /futures/ service.
let futuresStatusBusy=false;
let futuresControlBusy=false;
let futuresSnapshot=null;
// Recompute buttons whenever the status snapshot or busy state changes.
function syncFuturesButtons(){
 const s=futuresSnapshot,liveOn=$("futuresLiveOn"),liveOff=$("futuresLiveOff");
 if(!s){for(const el of [liveOn,liveOff])if(el)el.disabled=true;return;}
 const liveReady=s.mode==="live"?(s.workerRunning===true&&s.workerError==null):(s.liveEngineAvailable===true&&s.liveWorkerRunning===true&&s.liveWorkerError==null);
 const liveEnabled=s.liveControl?.enabled===true;
 if(liveOn&&liveOff){
  liveOn.disabled=futuresControlBusy||!liveReady||s.liveHalted===true||s.halted===true||liveEnabled;
  liveOff.disabled=futuresControlBusy||!liveReady||!liveEnabled;
  liveOn.textContent=liveEnabled?"实盘已开启":"开启实盘";
  liveOff.textContent=liveEnabled?"关闭实盘":"实盘已关闭";
 }
}
function futuresNotice(message){put("futuresNotice",message);}
function futuresMoney(value){
 const n=Number(value);
 return Number.isFinite(n)?(n>=0?"+":"")+n.toFixed(4)+" U":"—";
}
function renderFuturesStatus(s){
 if(!s||typeof s!=="object")throw Error("永续机器人返回数据格式错误");
 const live=s.liveControl?.enabled===true;
 const ctl=s.control||{};
 const liveReady=s.mode==="live"?(s.workerRunning===true&&s.workerError==null):(s.liveEngineAvailable===true&&s.liveWorkerRunning===true&&s.liveWorkerError==null);
 put("futuresState",!liveReady?"实盘引擎未就绪":(s.liveHalted===true||s.halted===true)?"风控锁定":live?"实盘运行中":"实盘已关闭");
 put("futuresMode","BTCUSDC 永续实盘");
 put("futuresEntryState",ctl.emergency_stop?"紧急锁定":ctl.entry_enabled===false?"暂停新开仓":"策略监控中");
 put("futuresLiveState",!liveReady?"实盘引擎未就绪":live?"实盘下单已开启":"实盘下单关闭");
 const preflightState=s.preflight||{};
 const exchangeState=preflightState.authenticated===true?"已认证连接":
  ["exchange_cooldown","exchange_access_denied"].includes(preflightState.blocker)?"访问受限":
  preflightState.blocker==="authenticated_preflight_failed"?"认证失败":"未验证";
 put("futuresExchange",s.exchangeAccess||s.marketHealth?.status||exchangeState);
 const feed=s.marketStream||{};
 const feedState=feed.connected&&feed.fresh?"标记价格WebSocket正常":feed.connected?"标记价格WebSocket数据过期":"标记价格WebSocket未连接";
 const klineSources=s.liveSignal?.candleDataSources||{};
 const klineSummary=["4h","1h","15m","5m","1m"].map(tf=>tf+":"+(klineSources[tf]==="websocket"?"WS":klineSources[tf]==="rest_fallback"?"REST补偿":"待接收")).join(" / ");
 const feedAge=feed.messageAgeSeconds==null?"—":Number(feed.messageAgeSeconds).toFixed(2)+"秒";
 const flow=Number(feed.aggressiveBuyQtySinceConnect||0).toFixed(4)+" / "+Number(feed.aggressiveSellQtySinceConnect||0).toFixed(4)+" BTC";
 put("futuresMarketFeed",feedState+" · BTCUSDC行情 "+klineSummary+" · 最近消息 "+feedAge);
 put("futuresAggFlow",flow);
 const scan=s.liveSignal||{};
 const scanLabels={WAIT:"等待策略条件",SIGNAL:scan.addEntryGate?.allowed===false?"策略信号通过，等待补仓资格":"已形成候选信号",CANDIDATE:"候选信号核验中",ORDERING:"正在提交订单",POSITION_OPEN:"已有持仓/已开仓",BLOCKED:"暂不允许开仓"};
 const strategyVersion=String(scan.strategyVersion||scan.signal?.strategy_version||s.strategyVersion||"");
 const strategyLabel=strategyVersion===FUTURES_V4_3_STRATEGY_VERSION?"超短线双向V4.3（趋势优先）":strategyVersion===FUTURES_V4_2_STRATEGY_VERSION?"超短线双向V4.2（兼容）":strategyVersion===FUTURES_V4_STRATEGY_VERSION?"超短线双向V4（多空独立）":/BTCUSDC_SWING_V3_6_TREND_PULLBACK_15M_5M_CONFIRM_TP_PCT_FLOOR/.test(strategyVersion)?"波段V3.6（趋势+回踩+反转）":/BTCUSDC_ADD_V2_15M_PRIMARY_5M_SOFT_CONFIRM/.test(strategyVersion)?"补仓信号V2":/BTCUSDC_SWING_V3_2_INDEPENDENT_NEW_ADD_15M_5M_TP1H/.test(strategyVersion)?"独立信号V3.2":/BTCUSDC_SWING_V3_1_4H_TREND_1H_CONTEXT_15M_MULTI_SETUP_5M_MULTI_TRIGGER_TP1H/.test(strategyVersion)?"波段V3.1":/BTCUSDC_SWING_V2_4H_TREND_1H_RECENT_PULLBACK_15M_CONFIRM_TP1H/.test(strategyVersion)?"波段V2":/BTCUSDC_SWING_V1_4H_TREND_1H_PULLBACK_15M_CONFIRM_TP1H/.test(strategyVersion)?"波段V1":(strategyVersion||"版本待确认");
 put("futuresSignalStatus","["+strategyLabel+"] "+(scanLabels[scan.status]||"等待实盘扫描"));
 put("futuresSignalSide",scan.side==="BUY"?"做多":scan.side==="SELL"?"做空":"—");
 const priceFmt=v=>v===null||v===undefined||!Number.isFinite(Number(v))?"—":Number(v).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
 put("futuresSignalPrices",priceFmt(scan.signalPrice??scan.triggerPrice)+" / "+priceFmt(scan.lastPrice));
 put("futuresSignalStops","V4超短线双向新开仓：趋势延续、顺势回踩、逆势短线反转、短线结构突破。多空独立扫描；4小时和1小时仅作背景，15分钟形成形态、5分钟确认。补仓独立判断，距离门槛8%/10%；机器人只管理止盈，不设置止损。");
 const checks=scan.checks||{};
 const pullback15=scan.trendPullback15m===true;
 const pullback5=scan.trendPullbackConfirmed5m===true;
 const reversalSide=scan.reversalSide;
 const reversal5=scan.reversalConfirmed5m===true;
 const entryPath=scan.signal?.snapshot?.entryPath||scan.signal?.entryPath||scan.entryPath||"";
 const channelText=(active,detail)=>active?"已触发 · "+detail:"当前未触发";
 put("futuresTrendPath",channelText(entryPath==="TREND"||checks["开仓条件"]?.includes("趋势通道"),"4小时趋势方向+1小时背景+15/5分钟确认"));
 put("futuresPullbackPath",channelText(pullback15,"15分钟EMA20回踩形态")+(pullback15?(pullback5?"；5分钟轻量确认通过":"；等待5分钟轻量确认"):""));
 put("futuresReversalPath",channelText(Boolean(reversalSide),reversalSide==="BUY"?"15分钟扫低收复做多":reversalSide==="SELL"?"15分钟扫高受阻做空":"15分钟扫流动性反转")+(reversalSide?(reversal5?"；5分钟确认通过":"；等待5分钟确认"):""));
 const checkRows=[
  ["futuresCheck4h",checks["4小时主趋势"]],
  ["futuresCheck1h",checks["1小时趋势背景"]],
  ["futuresCheck15m",checks["15分钟入场形态"]],
  ["futuresCheck5m",checks["5分钟辅助确认"]??checks["5分钟入场触发"]],
  ["futuresCheck1hTP",checks["1小时结构止盈"]],
  ["futuresCheckAdd",scan.addEntryGates?.[scan.side]?.reason||
    (scan.signalType==="ADD"?"通过：独立补仓信号与原有价格距离资格均满足":
     scan.status==="SIGNAL"?"通过：新开仓信号满足原策略条件":"补仓独立使用15分钟形态+5分钟确认，并另行核验价格距离")]
 ];
 for(const [id,value] of checkRows){
  const el=$(id),message=value||"等待数据";
  if(el){el.textContent=message;const card=el.closest(".futures-check");if(card){
   card.classList.remove("pass","wait","fail");
   const tone=/^通过/.test(message)?"pass":/^未满足|等待|数据不足/.test(message)?"wait":null;
   if(tone)card.classList.add(tone);
  }}
 }
 const scanTime=scan.updatedAt?new Date(Number(scan.updatedAt)*1000).toLocaleTimeString("zh-CN",{hour12:false}):"尚无扫描时间";
 put("futuresCandleData","");
 const candleCounts=scan.klineCount||{}, required=scan.requiredKlines||{};
 const countText=["4h","1h","15m","5m"].map(tf=>tf+" "+(candleCounts[tf]??0)+"/"+(required[tf]??"—")+"根").join(" · ");
 put("futuresSignalReason",(scan.reason||"等待策略条件")+" · "+countText+(scanTime==="尚无扫描时间"?"":" · 更新于 "+scanTime));
   const v4Diag=scan.newEntryDiagnostics||{},v4Sides=v4Diag.sideDiagnostics||scan.sideDiagnostics||{};
  const v4Candidates=Array.isArray(scan.newEntryCandidates)?scan.newEntryCandidates:[];
  const v4Names={TREND_CONTINUATION:"趋势延续",TREND_PULLBACK:"顺势回踩",COUNTERTREND_REVERSAL:"逆势短线反转",SHORT_TERM_BREAKOUT:"短线结构突破",FIVE_MINUTE_PULLBACK:"5分钟回踩"};
  const v4Price=v=>v===null||v===undefined||!Number.isFinite(Number(v))?"—":Number(v).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2});
  const v4Location=scan.priceLocation||v4Diag.priceLocation||{};
  put("futuresPriceLocation",v4Location.available?(v4Location.label+" · "+Number(v4Location.positionPct).toFixed(1)+"% · 区间 "+v4Price(v4Location.rangeLow)+"—"+v4Price(v4Location.rangeHigh)):"区间样本不足；不影响多空扫描");
  const v4Micro=scan.microTiming1m||v4Diag.microTiming1m||{};
  const microLabel=v=>v?.available?(v.direction==="BUY"?"偏多":v.direction==="SELL"?"偏空":"中性")+"（"+(v.trigger||"辅助")+"）":"不可用（仅辅助，不拦截）";
  put("futuresMicroTiming1m","多 "+microLabel(v4Micro.BUY)+" · 空 "+microLabel(v4Micro.SELL));
  for(const [side,signalId,detailId] of [["BUY","futuresBuyEntrySignal","futuresBuyEntryDetails"],["SELL","futuresSellEntrySignal","futuresSellEntryDetails"]]){
   const item=v4Sides[side]||{},candidate=v4Candidates.find(x=>x.side===side)||item.signal||null;
   const fresh=item.signalFresh!==false&&candidate!==null;
   const stateText=item.status==="SIGNAL"&&fresh?"有效候选":item.status==="STALE"?"形态已过期":"等待条件";
   put(signalId,stateText+" · "+(v4Names[item.entryChannel||candidate?.entryChannel]||"未形成通道"));
   put(detailId,[candidate?("形态："+(candidate.setup15||candidate.setup||"")+"；信号价："+v4Price(candidate.price)):null,
     item.reason||"等待该方向独立信号",item.checks?.["5分钟辅助确认"]||null,
     item.priceLocation?.label?("价格位置："+item.priceLocation.label+" "+Number(item.priceLocation.positionPct||0).toFixed(1)+"%"):null,
     item.microTiming1m?.label||null,
     candidate?.entryQualityScore!==undefined?("位置评分："+candidate.entryQualityScore):null].filter(Boolean).join("；"));
  }
  const v4SignalSides=Array.isArray(scan.newEntrySignalSides)?scan.newEntrySignalSides:(v4Diag.signalSides||[]);
  put("futuresSignalStatus","[超短线双向"+(strategyVersion===FUTURES_V4_3_STRATEGY_VERSION?"V4.3":strategyVersion===FUTURES_V4_2_STRATEGY_VERSION?"V4.2":"V4")+"] "+(scan.status==="SIGNAL"?"已形成有效候选":"等待多空独立条件"));
  put("futuresSignalSide",v4SignalSides.length===2?"多空均有候选":v4SignalSides.includes("BUY")?"做多候选":v4SignalSides.includes("SELL")?"做空候选":"暂无新开仓候选");
  put("futuresSignalPrices",v4SignalSides.length?v4SignalSides.map(side=>(side==="BUY"?"多 ":"空 ")+v4Price(v4Candidates.find(c=>c.side===side)?.price)).join(" / "):"— / "+v4Price(scan.lastPrice));
  put("futuresSignalStops","V4.3趋势优先双向短线：多空独立评估；4小时/1小时仅作背景，已确认的15分钟形态+5分钟确认优先。五类入场通道：趋势延续、顺势回踩、逆势扫流动性反转、短线结构突破、5分钟回踩。逆势反转要求15分钟扫流动性形态+5分钟强确认；1分钟仅辅助择时，不作硬门槛。补仓独立判断，第二/第三笔不利偏离门槛为8%/10%；机器人只管理止盈，不设置止损。");
  const v4Rows=[["futuresTrendPath","趋势延续"],["futuresPullbackPath","顺势回踩"],["futuresReversalPath","逆势反转"],["futuresBreakoutPath","短线突破"],["futuresMicroPullbackPath","5分钟回踩"]];
  for(const [id,key] of v4Rows)put(id,["BUY","SELL"].map(side=>(side==="BUY"?"多":"空")+"："+((v4Sides[side]?.channels||{})[key]||"未触发")).join("；"));
  const bb=v=>v===null||v===undefined||!Number.isFinite(Number(v))?"—":(Number(v)*100).toFixed(1)+"%";
 put("futuresBollingerContext","4小时EMA50/200 "+priceFmt(scan.ema50_4h)+" / "+priceFmt(scan.ema200_4h)+" · 1小时EMA20/50 "+priceFmt(scan.ema20_1h)+" / "+priceFmt(scan.ema50_1h));
 put("futuresTargetPrice",priceFmt(scan.structureTargetPrice??scan.targetPrice??scan.signal?.targetStructure));
 const estimatedTp=scan.estimatedTakeProfitPrice;
 const estimatedNet=scan.estimatedTakeProfitNetUSDC;
 put("futuresEstimatedTp",priceFmt(estimatedTp));
 put("futuresEstimatedNet",estimatedNet!==null&&estimatedNet!==undefined&&Number.isFinite(Number(estimatedNet))?
  Number(estimatedNet).toFixed(4)+" USDC":"—");
 put("futuresTpEstimateStatus",scan.estimatedTakeProfitStatus||
  "预计止盈价按当前价格和金额计算；成交后使用真实均价与数量重算。");
 const sizing=s.liveSizing||{};
 const marginInput=$("futuresMarginUsdc");
 if(marginInput&&document.activeElement!==marginInput){
  marginInput.value=sizing.margin_usdc==null?"":String(sizing.margin_usdc);
 }
 put("futuresMarginSaved",sizing.margin_usdc==null?
  "尚未设置金额。保存后可用于新方向首笔开仓。补仓按该方向首笔金额的110%/120%计算。":
  "服务器已保存：新方向首笔 "+Number(sizing.margin_usdc).toFixed(2)+" USDC；已有方向补仓按各自首笔基准的110%/120%计算。");
 put("futuresMarginState",sizing.margin_usdc==null?"未设置":"已保存");
 const wallet=s.futuresWallet||{},assets=wallet.assets||{};
 const realWallet=wallet.status==="ok"||wallet.status==="stale";
 const fmt=v=>v===null||v===undefined||!Number.isFinite(Number(v))?"—":Number(v).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:4});
 const usdt=assets.USDT||{},usdc=assets.USDC||{};
 put("futuresRealUsdt",realWallet?fmt(usdt.walletBalance):"—");
 put("futuresFreeUsdt",realWallet?fmt(usdt.availableBalance):"—");
 put("futuresRealUsdc",realWallet?fmt(usdc.walletBalance):"—");
 put("futuresFreeUsdc",realWallet?fmt(usdc.availableBalance):"—");
 const known=v=>v!==null&&v!==undefined&&Number.isFinite(Number(v));
 const total=known(usdt.walletBalance)&&known(usdc.walletBalance)?Number(usdt.walletBalance)+Number(usdc.walletBalance):null;
 put("futuresRealTotal",realWallet&&total!==null?fmt(total)+" U":"—");
 put("futuresWalletAsOf",realWallet&&wallet.asOf?"币安 U 本位合约账户 · 更新于 "+stamp(Date.parse(wallet.asOf)):"尚未取得币安账户余额");
 const walletState=$("futuresWalletState");
 if(walletState){walletState.className="pill"+(wallet.status==="ok"?" good":wallet.status==="stale"?" bad":"");walletState.textContent=wallet.status==="ok"?"实时账户余额":wallet.status==="stale"?"余额数据已过期":wallet.status==="exchange_restricted"?"交易所暂时限制访问":"账户余额不可用";}
 const livePositions=Array.isArray(s.livePositions)?s.livePositions:(Array.isArray(s.positions)?s.positions:[]);
 const liveTrades=Array.isArray(s.liveTrades)?s.liveTrades:(Array.isArray(s.history)?s.history:[]);
 put("futuresPositions",String(livePositions.length));
 put("futuresClosed",String(s.liveClosedTrades??liveTrades.length));
 put("futuresPnL",futuresMoney(s.liveRealizedPnL));
 put("futuresLeverage",String(ctl.leverage||s.leverageConfigured||30)+"x / 上限30x");
 put("futuresMarginMode",s.marginMode==="CROSSED"?"全仓（CROSSED）":"等待全仓模式确认");
 const entryCountOf=p=>{const n=Number(p?.entryCount??p?.entry_count);return Number.isInteger(n)&&n>=0?n:1;};
 const longCount=livePositions.filter(p=>String(p.positionSide||p.side||"").toUpperCase()==="LONG"||String(p.side||"").toUpperCase()==="BUY").reduce((sum,p)=>sum+entryCountOf(p),0);
 const shortCount=livePositions.filter(p=>String(p.positionSide||p.side||"").toUpperCase()==="SHORT"||String(p.side||"").toUpperCase()==="SELL").reduce((sum,p)=>sum+entryCountOf(p),0);
 put("futuresPositionLimit",s.positionMode==="HEDGE"?"多单 "+longCount+"/3（剩余 "+Math.max(0,3-longCount)+"） · 空单 "+shortCount+"/3（剩余 "+Math.max(0,3-shortCount)+"）":"需先切换币安双向持仓模式");
 put("futuresRisk","最近12根已收盘1小时结构止盈 · 最低预估净利润为总持仓名义价值的0.7% · 不设止损");
 put("futuresDailyEntries",String(s.liveEntriesToday??s.entriesToday??"—"));
 const lossCount=s.liveConsecutiveLosses??s.dailyStopLosses??s.consecutiveLosses;
 const lossLimit=s.dailyStopLossLimit==null?null:Number(s.dailyStopLossLimit);
 put("futuresLossStreak",lossLimit===null?"不启用自动止损次数锁定":(lossCount==null?"暂无记录":String(lossCount)+" / "+String(lossLimit)+"（达到"+String(lossLimit)+"次锁定）"));
 futuresSnapshot=s;syncFuturesButtons();
 const addMonitor=s.addEntryMonitor||{};
 const addMonitorRoot=$("futuresAddMonitor");
 if(addMonitorRoot){
  addMonitorRoot.replaceChildren();
  for(const key of ["LONG","SHORT"]){
   const m=addMonitor[key]||{};
   const row=node("div","add-monitor-row");
   const head=node("div","add-monitor-head");
   head.append(node("span","",key==="LONG"?"多单补仓":"空单补仓"));
   const stateLabel={NO_POSITION:"无持仓",LIMIT_REACHED:"已达上限",DATA_UNAVAILABLE:"数据不可用",WAIT_DISTANCE:"等待价格距离",WAIT_SIGNAL:"等待策略信号",READY:"补仓条件满足"}[m.status]||"状态待确认";
   const tone=m.status==="READY"?"ready":m.status==="WAIT_DISTANCE"||m.status==="WAIT_SIGNAL"?"wait":m.status==="DATA_UNAVAILABLE"?"fail":"";
   head.append(node("span","add-monitor-state "+tone,stateLabel));row.append(head);
   const grid=node("div","add-monitor-grid");
   const metric=(label,value)=>{const box=node("div","add-monitor-metric");box.append(node("small","",label));box.append(node("b","",value));return box;};
   grid.append(metric("当前真实成交笔数",String(m.entryCount??0)+"/3"));
   grid.append(metric("下一笔补仓",m.nextEntryCount?("第"+m.nextEntryCount+"笔"):"—"));
   const marginFmt=v=>v===null||v===undefined||!Number.isFinite(Number(v))?"—":Number(v).toFixed(2)+" USDC";
   grid.append(metric("首笔保证金基准",marginFmt(m.firstEntryMarginUSDC)));
   grid.append(metric("下一笔计划保证金",marginFmt(m.nextEntryMarginUSDC)));
   grid.append(metric("第二笔 / 第三笔金额",marginFmt(m.secondEntryMarginUSDC)+" / "+marginFmt(m.thirdEntryMarginUSDC)));
   grid.append(metric("补仓参考价",priceFmt(m.referencePrice)));
   grid.append(metric("当前扫描价",priceFmt(m.currentPrice)));
   grid.append(metric("当前不利偏离",m.currentAdverseDistanceUSDC==null?"—":(m.currentAdverseDistancePct==null?"—":Number(m.currentAdverseDistancePct).toFixed(3)+"%")+" · "+Number(m.currentAdverseDistanceUSDC).toLocaleString("en-US",{maximumFractionDigits:2})+" USDC"));
   grid.append(metric("要求严格超过",m.requiredDistancePct==null?"—":Number(m.requiredDistancePct).toFixed(1)+"% · 约"+Number(m.requiredDistanceUSDC||0).toLocaleString("en-US",{maximumFractionDigits:2})+" USDC"));
   grid.append(metric("价格距离条件",m.thresholdTriggered?"已触发":"未触发"));
   grid.append(metric("同向策略信号",m.signalMatched?"已出现":"未出现"));
   const vol=m.volatilityReference||{};
   grid.append(metric("1小时ATR参考",vol.available?priceFmt(vol.atrUSDC)+" ("+Number(vol.atrPercent||0).toFixed(3)+"%)":"数据不足"));
   grid.append(metric("当前偏离/ATR",m.distanceInATR==null?"—":Number(m.distanceInATR).toFixed(2)+" ATR"));
   grid.append(metric("信号年龄",m.signalAgeSeconds==null?"—":Number(m.signalAgeSeconds).toFixed(0)+" 秒"));
   grid.append(metric("15分钟补仓形态",m.addSignalChecks?.["15分钟补仓形态"]||"等待独立补仓扫描"));
   grid.append(metric("5分钟补仓确认",m.addSignalChecks?.["5分钟补仓确认"]||"等待独立补仓扫描"));
   grid.append(metric("追价保护",m.addSignalChecks?.["追价保护"]||"等待补仓信号"));
   grid.append(metric("15分钟主形态类型",m.addSignalSetup||"等待主形态"));
   grid.append(metric("5分钟触发类型",m.addSignalTrigger||"等待轻量确认"));
   row.append(grid);
   row.append(node("div","record-note",m.addSignalReason||m.reason||"等待后端补仓状态"));
   if(m.activation)row.append(node("div","record-note","触发价 "+priceFmt(m.activation.triggerPrice)+" · 触发时偏离 "+(m.activation.distancePct==null?"—":Number(m.activation.distancePct).toFixed(3)+"%")+"（要求严格超过 "+(m.activation.requiredDistancePct==null?"—":Number(m.activation.requiredDistancePct).toFixed(1)+"%")+"） · "+Number(m.activation.distanceUSDC||0).toFixed(2)+" USDC"));
   addMonitorRoot.append(row);
  }
  if(!addMonitorRoot.childNodes.length)addMonitorRoot.append(node("div","mini","补仓监控数据暂不可用"));
 }
 const addHistoryRoot=$("futuresAddHistory");
 if(addHistoryRoot){
  addHistoryRoot.replaceChildren();
  const events=Array.isArray(s.addEntryHistory)?s.addEntryHistory:[];
  for(const event of events.slice(-12).reverse()){
   const row=node("div","record-row");
   const direction=event.side==="BUY"?"多单":event.side==="SELL"?"空单":String(event.side||"方向未知");
   const eventLabel={DISTANCE_TRIGGERED:"价格距离触发",READY:"距离与同向信号均满足",ORDER_PENDING:"补仓订单提交中",FILLED:"补仓真实成交",ORDER_REJECTED:"交易所确认未接受",FAILED:"补仓执行异常"}[event.event]||"补仓状态变化";
   row.append(node("strong","",direction+" · 第"+String(event.entryCount||"—")+"笔 · "+eventLabel));
   let detail=[];
   if(event.triggerPrice!=null)detail.push("触发价 "+priceFmt(event.triggerPrice));
   if(event.distancePct!=null)detail.push("偏离 "+Number(event.distancePct).toFixed(3)+"%");
   if(event.distanceUSDC!=null)detail.push(Number(event.distanceUSDC).toFixed(2)+" USDC");
   if(event.fillAveragePrice!=null)detail.push("成交均价 "+priceFmt(event.fillAveragePrice));
   if(event.executionPrice!=null)detail.push("提交参考价 "+priceFmt(event.executionPrice));
   if(event.error)detail.push(String(event.error));
   row.append(node("span","",detail.join(" · ")||"—"));
   addHistoryRoot.append(row);
  }
  if(!events.length)addHistoryRoot.append(node("div","mini","尚无补仓距离触发记录；当前状态以实时条件判断为准。"));
 }
 const pos=$("futuresPositionList");pos.replaceChildren();
 for(const p of livePositions){
  const row=node("div","record");
  const rawSide=String(p.positionSide||p.side||"—").toUpperCase();
  const side=rawSide==="LONG"||rawSide==="BUY"?"多单":rawSide==="SHORT"||rawSide==="SELL"?"空单":rawSide;
  const entry=p.entryPrice??p.entry??"—",qty=p.quantity??p.qty??"—",tp=p.tp??p.takeProfit??p.tpPrice??null;
  const structure=p.target_structure??p.targetStructure??null;
  const tpAlgoId=p.tp_algo_id??p.tpAlgoId??null;
  const minProfit=p.tp_min_net_profit_usdc??p.takeProfitMinNetProfitUSDC;
  const minProfitPct=p.tp_min_net_profit_pct??p.takeProfitMinNetProfitPct;
  const positionNotional=p.tp_position_notional_usdc??p.takeProfitPositionNotionalUSDC;
  const estimated=p.tp_estimated_net_profit_usdc??p.takeProfitEstimatedNetProfitUSDC,adjusted=p.tp_floor_adjusted??p.takeProfitFloorAdjusted;
  const filledEntries=entryCountOf(p);
  row.append(node("strong","",side+" · BTCUSDC · "+filledEntries+"/3笔"));
  row.append(node("div","record-note","开仓均价 "+priceFmt(entry)+" · 持仓数量 "+qty));
  row.append(node("div","record-note","原始摆动结构参考价 "+(structure===null||structure===undefined?"旧仓未记录":priceFmt(structure))));
  row.append(node("div","record-note",(tpAlgoId?"当前止盈委托价 ":"台账止盈价 ")+
   (tp===null||tp===undefined?"未记录":priceFmt(tp))+
   (tpAlgoId?" · 已登记委托ID "+String(tpAlgoId):" · 委托ID未记录/未核验")+
   " · 止损由本人管理，机器人不设置止损"));
  row.append(node("div","record-note","止盈净利润底线 "+(minProfitPct!==null&&minProfitPct!==undefined&&Number.isFinite(Number(minProfitPct))?Number(minProfitPct).toFixed(2)+"%":"旧仓未记录")+(positionNotional!==null&&positionNotional!==undefined&&Number.isFinite(Number(positionNotional))?" × 名义价值 "+Number(positionNotional).toFixed(2)+" USDC":"")+(minProfit!==null&&minProfit!==undefined&&Number.isFinite(Number(minProfit))?" · "+Number(minProfit).toFixed(4)+" USDC":"")));
  row.append(node("div","record-note","当前止盈预计净利润 "+(estimated!==null&&estimated!==undefined&&Number.isFinite(Number(estimated))?Number(estimated).toFixed(4)+" USDC":"旧仓未记录，暂不可估算")));
  row.append(node("div","record-note","利润下限外移 "+(typeof adjusted==="boolean"?(adjusted?"是，已外移止盈价":"否，沿用结构位"):"旧仓未记录")));
  pos.append(row);
 }
 if(!pos.childNodes.length)pos.append(node("div","mini","当前没有实盘持仓"));
 const hist=$("futuresHistory");hist.replaceChildren();
 for(const t of liveTrades.slice(-8).reverse()){const row=node("div","record-row");row.append(node("strong","",String(t.symbol||"BTCUSDC")+" · "+String(t.side||"实盘交易")));row.append(node("span","",futuresMoney(t.net)+" · "+String(t.reason||"已平仓")));hist.append(row);}
 if(!hist.childNodes.length)hist.append(node("div","mini","暂无实盘成交记录"));
 const pre=s.preflight||{};
 const blocker=String(pre.blocker||"");
 let notice;
 if(s.halted===true||s.liveHalted===true) notice="系统安全锁定："+String(s.haltReason||"存在未确认的实盘安全状态，已禁止新开仓");
 else if(s.liveWorkerError) notice="实盘引擎异常："+s.liveWorkerError;
 else if(blocker==="ready_for_explicit_owner_confirmation"&&live) notice="预检查已通过，负责人确认已生效；实盘下单开关已开启。";
 else if(blocker==="ready_for_explicit_owner_confirmation"&&!live) notice="预检查已通过，等待你在 App 点击“开启实盘”完成最终确认。";
 else if(blocker==="trade_permission_test_not_run"&&live) notice="当前下单开关显示开启，但启动时未执行交易权限测试；请先关闭实盘开关，再通过手动开启流程完成验收。";
 else if(blocker==="trade_permission_test_not_run") notice="交易权限测试尚未执行；此测试只会在你手动点击开启实盘时进行，不会自动下单。";
 else if(blocker) notice="实盘尚未满足开启条件："+blocker;
 else notice=live?"实盘下单开关已开启，请持续监控真实账户。":"实盘下单开关当前关闭；策略与行情状态继续读取。";
 futuresNotice(notice);
}
let futuresMarginBusy=false;
async function saveFuturesMargin(){
 if(futuresMarginBusy)return;
 const input=$("futuresMarginUsdc");
 const amount=Number(input?.value);
 if(!Number.isFinite(amount)||amount<=0||amount>1000000000){
  put("futuresMarginMessage","请输入大于 0 的有效 USDC 金额。");return;
 }
 futuresMarginBusy=true;
 $("futuresMarginSave").disabled=true;
 put("futuresMarginMessage","正在保存…");
 try{
  const r=await fetch("/futures/api/control",{method:"POST",credentials:"same-origin",
   headers:{"Content-Type":"application/json","X-ZL-Control":"v1"},
   body:JSON.stringify({action:"set_margin",payload:{margin_usdc:amount}})});
  const data=await r.json();
  if(!r.ok||data.ok!==true)throw Error(data.error||"HTTP "+r.status);
  put("futuresMarginMessage","保存成功！后续新开仓将使用 "+amount.toFixed(2)+" USDC 保证金。");
  await refreshFutures();
 }catch(e){put("futuresMarginMessage","保存失败："+String(e).slice(0,140));}
 finally{futuresMarginBusy=false;$("futuresMarginSave").disabled=false;}
}
async function fetchFuturesWithTimeout(url,options={},timeoutMs=7000){
 const controller=new AbortController();
 const timer=setTimeout(()=>controller.abort(),timeoutMs);
 try{return await fetch(url,{...options,signal:controller.signal});}
 catch(error){
  if(controller.signal.aborted)throw Error("请求超时（"+Math.round(timeoutMs/1000)+"秒），请检查连接后重试");
  throw error;
 }finally{clearTimeout(timer);}
}
async function futuresLiveControl(enabled){
 if(futuresControlBusy)return;
 if(enabled&&!confirm("确认使用真实币安账户开启 BTCUSDC 永续开仓？固定30倍杠杆，自动设置结构位止盈、不设置止损；可能损失全部投入保证金。"))return;
 if(!enabled&&!confirm("确认关闭新的实盘开仓？已有仓位不会被自动平仓，请自行在币安管理出场。"))return;
 futuresControlBusy=true;
 syncFuturesButtons();
 try{
  const r=await fetchFuturesWithTimeout("/futures/api/control",{method:"POST",credentials:"same-origin",
   headers:{"Content-Type":"application/json","X-ZL-Control":"v1"},
   body:JSON.stringify({action:enabled?"live_on":"live_off"})},15000);
  const data=await r.json();
  if(!r.ok||data.ok!==true)throw Error(data.error||"HTTP "+r.status);
  futuresNotice(enabled?"实盘开关已开启；后续信号按统一策略执行。":"实盘新开仓已关闭；现有持仓保护单继续有效。");
 }catch(e){
  const message=String(e?.message||e);
  futuresNotice(message.includes("请求超时")?"实盘开关请求超时，操作结果未确认；请先刷新状态，不要连续点击。":"实盘开关操作失败："+message.slice(0,130));
 }finally{
  futuresControlBusy=false;
  syncFuturesButtons();
  await refreshFutures();
 }
}
async function refreshFutures(){
 if(futuresStatusBusy)return;
 futuresStatusBusy=true;
 $("futuresRefresh").disabled=true;
 try{
  const r=await fetchFuturesWithTimeout("/futures/status",{credentials:"same-origin",cache:"no-store"},7000);
  if(!r.ok)throw Error("HTTP "+r.status);
  renderFuturesStatus(await r.json());
 }catch(e){
  futuresNotice("永续服务暂不可用："+String(e?.message||e).slice(0,130));
 }finally{
  futuresStatusBusy=false;
  $("futuresRefresh").disabled=false;
  syncFuturesButtons();
 }
}
function navigate(page){
 for(const el of document.querySelectorAll(".section-panel"))el.classList.toggle("active",el.id==="panel-"+page);
 for(const el of document.querySelectorAll(".tab"))el.classList.toggle("selected",el.dataset.go===page);
 if(page==="records")void loadMoreEventSignals();
 if(page==="event10ai")void refreshEvent10AiPage();
 if(page==="ai")void refreshAiResearch();
 if(page==="futures")void refreshFutures();
 if(page==="stats"||page==="event10")refreshTradeJournal();
 history.replaceState(null,"","#"+page);
 window.scrollTo({top:0,behavior:"instant"});
}
// Read-only connection probe for the active futures panel. This only queries
// /futures/status; it does not touch controls, orders, positions, or strategy.
let futuresConnectionProbeBusy=false;
async function refreshPageConnectionBadge(){
 if(location.hash!=="#futures"){refreshConnectionBadge();return;}
 if(futuresConnectionProbeBusy)return;
 futuresConnectionProbeBusy=true;
 try{
  const response=await fetch("/futures/status",{credentials:"same-origin",cache:"no-store"});
  if(!response.ok)throw Error("HTTP "+response.status);
  const snapshot=await response.json();
  if(!snapshot||typeof snapshot!=="object"||Array.isArray(snapshot))throw Error("永续状态响应无效");
  futuresConnectionOnline=true;
 }catch(error){
  futuresConnectionOnline=false;
 }finally{
  futuresConnectionProbeBusy=false;
  refreshConnectionBadge();
 }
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


let event10AiBusy=false;
function event10AiMetric(metric){
 return metric&&Number.isFinite(metric.accuracyPct)?
  metric.accuracyPct.toFixed(1)+"%（"+(metric.decided??metric.samples??0)+"轮）":"样本不足";
}
async function refreshEvent10AiPage(){
 if(event10AiBusy||document.hidden||!$("panel-event10ai")?.classList.contains("active"))return;
 event10AiBusy=true;
 const button=$("event10AiRefresh");if(button)button.disabled=true;
 try{
  const response=await fetch("/event10/api/ai",{credentials:"same-origin",cache:"no-store",
   headers:{"Accept":"application/json","Cache-Control":"no-cache"}});
  if(!response.ok)throw Error("HTTP "+response.status);
  const ai=await response.json();
  if(ai.ok!==true||ai.enabled!==true)throw Error(ai.error||"EVENT10_AI_UNAVAILABLE");
  const latest=ai.latest||{},stats=ai.stats||{},memory=ai.memory||{};
  pill("event10AiState",ai.configured===true?"good":"bad",ai.configured===true?"DeepSeek已配置":"AI凭据未确认");
  put("event10AiModel",(ai.provider||"DeepSeek")+" · "+(ai.model||"模型待确认"));
  put("event10AiConfigured",ai.configured===true?"已配置":"未配置");
  put("event10AiDirection",latest.direction==="UP"?"看涨 UP":latest.direction==="DOWN"?"看跌 DOWN":latest.direction==="WAIT"?"观望 WAIT":"等待预测");
  put("event10AiConfidence",(Number.isFinite(latest.confidence)?(latest.confidence*100).toFixed(1)+"%":"—")+" · "+(latest.status||"—"));
  put("event10AiAnalysisTime",latest.createdAt?stamp(latest.createdAt):"尚无预测");
  put("event10AiWindow",latest.createdAt?stamp(latest.createdAt)+" — "+stamp(latest.expiresAt)+
   " · "+(Number.isFinite(latest.referencePrice)?Number(latest.referencePrice).toLocaleString("en-US",{maximumFractionDigits:2})+" USDT":"参考价缺失"):"—");
  put("event10AiReason",latest.reason||ai.lastError||"等待AI完成下一轮独立分析。");
  put("event10AiAccuracy",typeof stats.accuracyPct==="number"?stats.accuracyPct.toFixed(1)+"%":"样本不足");
  put("event10AiSettled",(stats.settled??0)+" / "+(stats.decided??0));
  put("event10AiCoverage",typeof stats.coveragePct==="number"?stats.coveragePct.toFixed(1)+"%":"—");
  put("event10AiUp",event10AiMetric(stats.byDirection?.UP));
  put("event10AiDown",event10AiMetric(stats.byDirection?.DOWN));
  const rolling=stats.rolling||{};
  put("event10AiRolling","20轮 "+event10AiMetric(rolling["20"])+" · 50轮 "+event10AiMetric(rolling["50"])+
   " · 100轮 "+event10AiMetric(rolling["100"]));
  const calibration=stats.calibration||{};
  put("event10AiCalibration","Brier "+(calibration.brierScore==null?"样本不足":calibration.brierScore)+
   " · ECE "+(calibration.expectedCalibrationErrorPct==null?"样本不足":calibration.expectedCalibrationErrorPct+"%"));
  put("event10AiRuleAccuracy",typeof stats.ruleAccuracyPct==="number"?stats.ruleAccuracyPct.toFixed(1)+"%":"样本不足");
  const regimes=stats.byRegime||{};
  put("event10AiRegimes",Object.keys(regimes).length?"市场环境："+Object.entries(regimes).map(([name,value])=>
   name+" "+event10AiMetric(value)).join("；"):"市场环境分组：样本不足");
  put("event10AiJournal",Number.isFinite(memory.journalRecords)?
   memory.journalRecords+" 条"+(Number.isFinite(memory.journalBytes)?" · "+(memory.journalBytes/1024).toFixed(1)+" KB":""):"—");
  put("event10AiSettledMemory",Number.isFinite(memory.settledCases)?memory.settledCases+" 条":"—");
  put("event10AiMemoryUsed",(memory.lastPredictionMemoryCases??0)+" 条近期 / "+
   (memory.lastPredictionSimilarCases??0)+" 条相似案例（最多检索8条）");
  put("event10AiLastWrite",memory.lastWriteAt?stamp(memory.lastWriteAt):"尚无写入时间");
  put("event10AiPending",Number.isFinite(memory.pendingSettlementCount)?String(memory.pendingSettlementCount):"—");
  const review=stats.learningReview||{},recommendations=Array.isArray(review.recommendations)?review.recommendations:[];
  put("event10AiReview",recommendations.length?recommendations.map(x=>x.priority+" · "+x.message).join("；"):
   "暂无触发阈值的复盘建议；继续积累已结算样本。");
  renderStableEventAiHistory("event10AiHistoryList",ai.history,"event10AiHistorySignature");
 }catch(error){
  pill("event10AiState","bad","暂不可用");
  put("event10AiReason","事件合约 AI 数据读取失败："+String(error.message||error).slice(0,150));
 }finally{
  event10AiBusy=false;if(button)button.disabled=false;
 }
}

// AI research panel: read-only summary endpoint; no trading controls or order calls.
let aiResearchBusy=false;
const aiNumber=v=>Number.isFinite(Number(v))?Number(v).toLocaleString("zh-CN"):"—";
const aiTime=v=>{const n=Number(v);return Number.isFinite(n)&&n>0?stamp(n):"—";};
async function refreshAiResearch(){
 if(aiResearchBusy||document.hidden||!$("panel-ai")?.classList.contains("active"))return;
 aiResearchBusy=true;
 const refreshButton=$("aiRefresh");if(refreshButton)refreshButton.disabled=true;
 try{
  const r=await fetch("/futures/api/ai-memory",{credentials:"same-origin",cache:"no-store"});
  if(!r.ok)throw Error("HTTP "+r.status);
  const d=await r.json();
  if(d.ok!==true)throw Error(d.error||"AI_MEMORY_UNAVAILABLE");
  const worker=d.worker||{},latest=d.latestDecision||null,t=d.tradeReconciliation||{};
  put("aiWorkerState",worker.running===true?"运行中":worker.error?"运行异常":"未运行");
  put("aiWorkerDetail",worker.running===true?"后台影子研究线程已启动":"后台线程未确认运行");
  put("aiApiState",d.apiConfigured===true?"DeepSeek API 已配置":"未配置 API Key");
  put("aiModelName",d.model||"—");put("aiStrategyVersion",d.strategyVersion||"—");
  put("aiLastCycle",aiTime(worker.lastCycleAt));
  put("aiLastResult",worker.lastResult?.analysis||worker.lastResult?.status||"暂无周期结果");
  put("aiSignalCases",aiNumber(d.signalCases));put("aiDecisionCount",aiNumber(d.aiDecisions));
  put("aiPendingCount",aiNumber(d.pendingDecisions));
  put("aiLatestSide",latest?.candidate_side==="BUY"?"做多候选":latest?.candidate_side==="SELL"?"做空候选":latest?.candidate_side||"—");
  put("aiLatestAction",latest?.action||"暂无分析");
  put("aiLatestConfidence",latest?.confidence==null?"—":(Number(latest.confidence)*100).toFixed(1)+"%");
  put("aiLatestStatus",latest?.status||"—");put("aiLatestTime",aiTime(latest?.created_at_ms));
  const channels=$("aiChannelStats");channels.replaceChildren();
  const entries=Object.entries(d.byChannel||{});
  if(!entries.length)channels.append(node("div","mini","尚未积累到有效信号案例；等待新信号进入 AI 记忆。"));
  for(const [name,sides] of entries){
   const card=node("div","record");card.append(node("strong","record-title",name));
   for(const [side,label] of [["BUY","多头 BUY"],["SELL","空头 SELL"]]){
    const v=sides?.[side]||{},rate=v.positiveRatePct==null?"样本不足":Number(v.positiveRatePct).toFixed(1)+"%";
    card.append(node("div","record-note",label+" · 15分钟方向正收益率 "+rate+" · 样本 "+aiNumber(v.sampled15mCount)));
   }
   channels.append(card);
  }
  put("aiFillCount",aiNumber(t.fillCount));
  put("aiRealizedPnl",t.realizedPnlComplete===false?"历史不完整":t.netAccountingComplete===false?"净盈亏暂不可用":t.realizedPnlUSDC==null?"等待成交同步":Number(t.realizedPnlUSDC).toFixed(4)+" USDC");
  put("aiCommission",t.commissionUSDC==null?"—":Number(t.commissionUSDC).toFixed(4)+" USDC");
  put("aiFunding",t.fundingUSDC==null?"—":Number(t.fundingUSDC).toFixed(4)+" USDC");
  put("aiCycles",t.fillCount?aiNumber(t.closedCycles)+" 已完成 / "+aiNumber(t.openCycles)+" 未完成":"—");
  put("aiReconcileNote",t.fillCount?
   "最后同步："+aiTime(t.lastSyncAtMs)+"；信号归因："+String(t.signalAttribution||"未关联")+"。资金费率按品种汇总，不分配到多空仓位。":
   "暂无可用成交数据。需服务器具备只读成交历史权限；此页面不会发出交易请求。");
  put("aiWorkerNote",(worker.error?"Worker 错误："+String(worker.error):worker.running?"AI 研究线程已启动。":"AI 研究线程尚未确认运行。")+
   (d.apiConfigured?" DeepSeek API 已配置。":" DeepSeek API 未配置，当前不会调用模型。")+
   " · 影子研究，不参与交易执行。");
  pill("aiWorkerState",worker.running===true&&!worker.error?"good":worker.error?"bad":"",worker.running===true&&!worker.error?"运行中":worker.error?"运行异常":"未运行");
 }catch(e){
  pill("aiWorkerState","bad","暂不可用");
  put("aiWorkerNote","AI 数据读取失败："+String(e).slice(0,160)+"。请检查永续服务和 AI 记忆接口。");
  put("aiApiState","未能核验");
 }finally{
  aiResearchBusy=false;if(refreshButton)refreshButton.disabled=false;
 }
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
$("futuresRefresh").addEventListener("click",()=>void refreshFutures());
if($("aiRefresh"))$("aiRefresh").addEventListener("click",()=>void refreshAiResearch());
if($("event10AiRefresh"))$("event10AiRefresh").addEventListener("click",()=>void refreshEvent10AiPage());


$("futuresMarginSave").addEventListener("click",()=>void saveFuturesMargin());
$("futuresLiveOn").addEventListener("click",()=>void futuresLiveControl(true));
$("futuresLiveOff").addEventListener("click",()=>void futuresLiveControl(false));
setInterval(()=>{if(location.hash==="#futures"&&!document.hidden)void refreshFutures();},10000);
setInterval(()=>{if(location.hash==="#ai"&&!document.hidden)void refreshAiResearch();},15000);
setInterval(()=>{if(location.hash==="#event10ai"&&!document.hidden)void refreshEvent10AiPage();},15000);
configureReverseAlertSetting();
$("refresh").addEventListener("click",()=>void refresh());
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
navigate(["event10","event10ai","futures","ai","stats","records","more"].includes(initial)?initial:"event10");
void refresh();
void refreshPageConnectionBadge();
setInterval(()=>void refreshPageConnectionBadge(),5000);
void checkHotUpdate();
setInterval(()=>void refresh(),10000);
// Beijing midnight resets only local manual trade counters; the strategy version comes from the live EVENT10 status.
setInterval(()=>{if(!document.hidden)refreshTradeJournal();},60000);
// On the 10-minute screen, show server-confirmed signals in around 3s while visible.
// Native Android notification service works independently when this page is hidden.
setInterval(()=>{if(location.hash==="#event10")void refreshEvent10Only();},3000);
setInterval(()=>{if(!document.hidden)void checkHotUpdate();},60000);
if("serviceWorker" in navigator)window.addEventListener("load",()=>navigator.serviceWorker.register("/app/sw.js",{scope:"/app/"}).catch(()=>{}));

// Final App restore redeploy trigger 2026-12-23; no runtime behavior change.

// Final public futures proxy restore deploy trigger 2026-12-23; no runtime behavior change.
