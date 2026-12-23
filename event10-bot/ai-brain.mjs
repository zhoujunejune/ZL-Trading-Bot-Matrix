// Independent EVENT10 AI decision brain. Research-only; never submits orders.
import fs from "node:fs";
import path from "node:path";

const HORIZON_MS=600_000;
const validDirection=x=>["UP","DOWN","WAIT"].includes(x);
const clamp=(v,n=1200)=>String(v??"").slice(0,n);
const finite=n=>Number.isFinite(n);
const round=(n,d=5)=>finite(n)?Number(n.toFixed(d)):null;

function readJournal(file){
  try{return fs.readFileSync(file,"utf8").split("\n").filter(Boolean).map(line=>JSON.parse(line));}
  catch(e){if(e.code==="ENOENT")return [];throw e;}
}
function appendJournal(file,row){
  fs.mkdirSync(path.dirname(file),{recursive:true,mode:0o750});
  fs.appendFileSync(file,JSON.stringify(row)+"\n",{encoding:"utf8",mode:0o600,flag:"a"});
}
function completedCases(rows,asOf,limit=24){
  const outcomes=new Map(rows.filter(x=>x.kind==="OUTCOME"&&finite(x.observedAt)&&x.observedAt<asOf&&
    (finite(x.recordedAt)?x.recordedAt<asOf:true))
    .map(x=>[x.predictionId,x]));
  return rows.filter(x=>x.kind==="PREDICTION"&&x.createdAt<asOf&&
    x.expiresAt<asOf&&outcomes.has(x.id))
    .map(x=>({p:x,o:outcomes.get(x.id)}))
    .sort((a,b)=>b.p.createdAt-a.p.createdAt).slice(0,limit)
    .map(({p,o})=>({direction:p.direction,correct:o.correct,changePct:o.changePct,
      confidence:p.confidence,regime:p.regime,reason:p.reason,
      createdAt:p.createdAt,observedAt:o.observedAt}));
}
function profile(cases){
  const decided=cases.filter(x=>x.direction==="UP"||x.direction==="DOWN");
  const hits=decided.filter(x=>x.correct===true).length;
  const byDirection={};
  for(const side of ["UP","DOWN"]){
    const a=decided.filter(x=>x.direction===side);
    byDirection[side]={samples:a.length,hits:a.filter(x=>x.correct===true).length,
      accuracyPct:a.length?round(a.filter(x=>x.correct===true).length*100/a.length,2):null};
  }
  return {samples:decided.length,hits,accuracyPct:decided.length?round(hits*100/decided.length,2):null,
    coveragePct:cases.length?round(decided.length*100/cases.length,2):null,byDirection};
}
function parseAnswer(raw){
  let v;
  try{v=JSON.parse(raw);}catch{throw Error("AI_INVALID_JSON");}
  if(!validDirection(v?.direction))throw Error("AI_DIRECTION_INVALID");
  if(!finite(v.confidence)||v.confidence<0||v.confidence>1)throw Error("AI_CONFIDENCE_INVALID");
  for(const k of ["reason","upCase","downCase","decisiveEvidence","risk","invalidation"])
    if(typeof v[k]!=="string"||v[k].trim().length<8)throw Error("AI_FIELD_INVALID_"+k);
  return {direction:v.direction,confidence:round(v.confidence,3),reason:clamp(v.reason),
    upCase:clamp(v.upCase),downCase:clamp(v.downCase),
    decisiveEvidence:clamp(v.decisiveEvidence),risk:clamp(v.risk),
    invalidation:clamp(v.invalidation)};
}
export function createEvent10AIBrain({env=process.env,clock=Date.now,fetcher=fetch}={}){
  const file=String(env.EVENT10_AI_JOURNAL_FILE||"/var/lib/zl-event10/ai-brain-v1.ndjson");
  let rows=readJournal(file),busy=false,settling=false,lastError=null,lastCallAt=null;
  const append=row=>{appendJournal(file,row);rows.push(row);};
  const stats=()=>{
    const preds=rows.filter(x=>x.kind==="PREDICTION");
    const outcomes=new Map(rows.filter(x=>x.kind==="OUTCOME").map(x=>[x.predictionId,x]));
    const settled=preds.map(p=>({p,o:outcomes.get(p.id)})).filter(x=>x.o);
    const decided=settled.filter(x=>x.p.direction==="UP"||x.p.direction==="DOWN");
    const hits=decided.filter(x=>x.o.correct===true).length;
    const ruleRows=rows.filter(x=>x.kind==="RULE_COMPARISON"&&x.ruleDirection);
    const agrees=ruleRows.filter(x=>x.aiDirection===x.ruleDirection);
    const conflicts=ruleRows.filter(x=>x.aiDirection&&x.aiDirection!==x.ruleDirection);
    const comparable=ruleRows.map(r=>({r,o:outcomes.get(r.predictionId)})).filter(x=>x.o);
    const ruleDecided=comparable.filter(x=>["UP","DOWN"].includes(x.r.ruleDirection));
    const ruleHits=ruleDecided.filter(x=>x.r.ruleDirection===x.o.actual).length;
    const agreementSettled=comparable.filter(x=>x.r.aiDirection===x.r.ruleDirection);
    const conflictSettled=comparable.filter(x=>x.r.aiDirection!==x.r.ruleDirection);
    const accuracy=a=>{const d=a.filter(x=>x.p.direction==="UP"||x.p.direction==="DOWN");return d.length?round(d.filter(x=>x.o.correct===true).length*100/d.length,2):null;};
    return {predictions:preds.length,settled:settled.length,decided:decided.length,wait:preds.filter(x=>x.direction==="WAIT").length,
      accuracyPct:decided.length?round(hits*100/decided.length,2):null,
      coveragePct:settled.length?round(decided.length*100/settled.length,2):null,
      up:{samples:decided.filter(x=>x.p.direction==="UP").length,hits:decided.filter(x=>x.p.direction==="UP"&&x.o.correct).length},
      down:{samples:decided.filter(x=>x.p.direction==="DOWN").length,hits:decided.filter(x=>x.p.direction==="DOWN"&&x.o.correct).length},
      ruleComparisons:ruleRows.length,ruleSettled:ruleDecided.length,
      ruleAccuracyPct:ruleDecided.length?round(ruleHits*100/ruleDecided.length,2):null,
      agreeSamples:agrees.length,conflictSamples:conflicts.length,
      agreementAccuracyPct:agreementSettled.length?round(agreementSettled.filter(x=>x.r.aiDirection===x.o.actual).length*100/agreementSettled.length,2):null,
      conflictAiAccuracyPct:conflictSettled.length?round(conflictSettled.filter(x=>x.r.aiDirection===x.o.actual).length*100/conflictSettled.length,2):null,
      officialEventContractResultsAvailable:false,
      metric:"BTCUSDT public index proxy movement at +600s; not official event-contract settlement or PnL"};
  };
  async function predict({snapshot,price,observedAt,ruleDirection=null}={}){
    if(!finite(price)||price<=0||!finite(observedAt)||observedAt>clock()+1000)
      return {status:"INVALID_SNAPSHOT"};
    const previous=rows.filter(x=>x.kind==="PREDICTION"&&x.createdAt<=observedAt)
      .sort((x,y)=>y.createdAt-x.createdAt)[0]||null;
    if(previous&&observedAt-previous.createdAt<HORIZON_MS){
      if(previous.status==="LOCKED")return {status:"ALREADY_LOCKED",prediction:previous};
      // Failed/unavailable attempts are not forecasts. Retry after a short cooldown
      // instead of freezing the AI lane for the full ten-minute horizon.
      if(observedAt-previous.createdAt<60_000)return {status:"RETRY_BACKOFF",prediction:previous};
    }
    const windowStart=observedAt;
    const id="ai10-"+observedAt;
    const prior=completedCases(rows,observedAt,24),learning=profile(prior);
    const model=String(env.EVENT10_AI_MODEL||env.DEEPSEEK_MODEL||"deepseek-flash");
    const key=env.EVENT10_AI_API_KEY||env.DEEPSEEK_API_KEY;
    const base={kind:"PREDICTION",id,windowStart,createdAt:observedAt,expiresAt:observedAt+HORIZON_MS,
      referencePrice:price,referenceSource:"BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY",
      model,promptVersion:"EVENT10_AI_BRAIN_V1",snapshot,ruleDirection,
      memoryCaseIds:prior.map(x=>String(x.createdAt)),learning};
    if(!key){
      const result={...base,direction:"WAIT",confidence:0,reason:"DeepSeek密钥未注入事件合约服务，本轮不生成方向。",
        upCase:"AI服务不可用，不能形成有效看涨判断。",downCase:"AI服务不可用，不能形成有效看跌判断。",
        decisiveEvidence:"当前预测标记为WAIT，不将规则方向冒充AI结论。",
        risk:"服务凭据缺失，方向判断不可用。",invalidation:"配置安全凭据并重新启动后再分析。",status:"WAIT_NO_KEY"};
      append(result);lastError="DEEPSEEK_KEY_NOT_CONFIGURED";return {status:result.status,prediction:result};
    }
    if(busy)return {status:"BUSY"};
    busy=true;lastCallAt=clock();
    try{
      const system="你是BTC十分钟事件合约的独立方向研究AI。必须独立判断UP、DOWN或WAIT，不得把规则引擎方向当成前提；规则方向只作对照，无规则信号也必须独立判断。只用决策时刻及之前的数据和已结算记忆，严禁未来信息。比较多空两边，说明证据、风险和失效条件。历史案例只是描述性记忆，不是模型权重训练。样本少降低信心。WAIT有效。不得声称官方结算或盈利。只输出一个JSON对象，字段为direction(UP/DOWN/WAIT)、confidence(0到1)、reason、upCase、downCase、decisiveEvidence、risk、invalidation。每个文本字段用简洁中文，控制在30至80字，不要输出Markdown或额外解释。";
      const body={model,messages:[{role:"system",content:system},{role:"user",content:
        "决策时间："+new Date(observedAt).toISOString()+"\n独立行情快照："+JSON.stringify(snapshot)+
        "\n规则方向（只作对照，可为空）："+String(ruleDirection||"NO_RULE_SIGNAL")+
        "\n严格早于本次决策且已结算的记忆："+JSON.stringify(prior)+
        "\n历史统计："+JSON.stringify(learning)+"\n请给出未来600秒方向判断。"}],
        response_format:{type:"json_object"},thinking:{type:"disabled"},max_tokens:2048,temperature:0.2};
      const response=await fetcher("https://api.deepseek.com/chat/completions",{method:"POST",
        headers:{"Authorization":"Bearer "+key,"Content-Type":"application/json"},
        signal:AbortSignal.timeout(60000),body:JSON.stringify(body)});
      if(!response.ok)throw Error("DEEPSEEK_HTTP_"+response.status);
      const payload=await response.json(),choice=payload?.choices?.[0];
      if(choice?.finish_reason!=="stop")throw Error("AI_RESPONSE_INCOMPLETE_"+clamp(choice?.finish_reason||"UNKNOWN",32));
      const answer=parseAnswer(choice?.message?.content||"");
      const prediction={...base,...answer,status:"LOCKED",lockedAt:clock(),
        reasoningTokens:payload?.usage?.completion_tokens_details?.reasoning_tokens??null};
      append(prediction);
      if(ruleDirection==="UP"||ruleDirection==="DOWN")
        append({kind:"RULE_COMPARISON",predictionId:id,at:clock(),aiDirection:answer.direction,ruleDirection});
      lastError=null;return {status:"LOCKED",prediction};
    }catch(e){
      lastError=clamp(e?.name==="TimeoutError"?"DEEPSEEK_TIMEOUT":e?.message,160);
      const fallback={...base,direction:"WAIT",confidence:0,status:"WAIT_AI_ERROR",
        reason:"AI本轮未能完整完成分析，因此不输出猜测方向。",
        upCase:"AI分析未完成，不能确认看涨证据。",
        downCase:"AI分析未完成，不能确认看跌证据。",
        decisiveEvidence:"本轮模型调用失败，WAIT为安全降级结果。",
        risk:lastError,invalidation:"模型服务恢复并在后续周期重新完成分析。"};
      append(fallback);return {status:fallback.status,prediction:fallback};
    }finally{busy=false;}
  }
  async function settleExpired(){
    if(settling)return 0;
    settling=true;
    try{
    const pending=rows.filter(x=>x.kind==="PREDICTION"&&!rows.some(o=>o.kind==="OUTCOME"&&o.predictionId===x.id)&&
      clock()>=x.expiresAt&&clock()<=x.expiresAt+15000);
    if(!pending.length)return 0;
      const r=await fetcher("https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT",
        {signal:AbortSignal.timeout(2500),headers:{Accept:"application/json"}});
      if(!r.ok)throw Error("AI_PROXY_SETTLEMENT_HTTP_"+r.status);
      const v=await r.json(),observedAt=Number(v?.time),closePrice=Number(v?.indexPrice);
      let count=0;
      for(const p of pending){
        if(v?.symbol!=="BTCUSDT"||!finite(observedAt)||!finite(closePrice)||closePrice<=0||
          observedAt<p.expiresAt||observedAt>p.expiresAt+15000||clock()-observedAt>5000)continue;
        const move=(closePrice/p.referencePrice-1)*100;
        const actual=move>0?"UP":move<0?"DOWN":"FLAT";
        const correct=p.direction==="UP"||p.direction==="DOWN"?p.direction===actual:null;
        append({kind:"OUTCOME",predictionId:p.id,observedAt,recordedAt:clock(),closePrice,
          changePct:round(move,6),actual,correct,source:"BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY",
          officialEventContractResult:false});
        count++;
      }
      return count;
    }catch(e){lastError=clamp(e?.message,160);return 0;}
    finally{settling=false;}
  }
  function recordRuleComparison(predictionId,ruleDirection){
    const p=rows.find(x=>x.kind==="PREDICTION"&&x.id===predictionId);
    if(!p||!["UP","DOWN"].includes(ruleDirection))return false;
    if(rows.some(x=>x.kind==="RULE_COMPARISON"&&x.predictionId===predictionId))return false;
    append({kind:"RULE_COMPARISON",predictionId,at:clock(),aiDirection:p.direction,ruleDirection});return true;
  }
  function recordRuleDirection(observedAt,ruleDirection){
    if(!finite(observedAt)||!["UP","DOWN"].includes(ruleDirection))return false;
    const p=rows.filter(x=>x.kind==="PREDICTION"&&x.createdAt<=observedAt&&
      x.expiresAt>=observedAt).sort((x,y)=>y.createdAt-x.createdAt)[0];
    return p?recordRuleComparison(p.id,ruleDirection):false;
  }
  function status(){
    const latest=rows.filter(x=>x.kind==="PREDICTION").at(-1)||null;
    const outcome=latest?rows.find(x=>x.kind==="OUTCOME"&&x.predictionId===latest.id)||null:null;
    return {enabled:true,provider:"DeepSeek",model:String(env.EVENT10_AI_MODEL||env.DEEPSEEK_MODEL||"deepseek-flash"),
      configured:!!(env.EVENT10_AI_API_KEY||env.DEEPSEEK_API_KEY),busy,lastError,lastCallAt,
      latest:latest?{id:latest.id,direction:latest.direction,confidence:latest.confidence,ruleDirection:latest.ruleDirection??null,
        reason:latest.reason,upCase:latest.upCase,downCase:latest.downCase,
        decisiveEvidence:latest.decisiveEvidence,risk:latest.risk,invalidation:latest.invalidation,
        createdAt:latest.createdAt,expiresAt:latest.expiresAt,status:latest.status,outcome}:null,
      stats:stats(),memory:{journalRecords:rows.length,settledCases:completedCases(rows,clock(),100).length,
        profile:profile(completedCases(rows,clock(),100))},
      officialEventContractResultsAvailable:false,realOrderPlaced:false};
  }
  return {predict,settleExpired,recordRuleComparison,recordRuleDirection,status};
}
