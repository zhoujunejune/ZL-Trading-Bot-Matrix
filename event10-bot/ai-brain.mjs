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
  (finite(x.recordedAt)?x.recordedAt<asOf:true)).map(x=>[x.predictionId,x]));
 return rows.filter(x=>x.kind==="PREDICTION"&&x.createdAt<asOf&&x.expiresAt<asOf&&outcomes.has(x.id))
  .map(x=>({p:x,o:outcomes.get(x.id)})).sort((a,b)=>b.p.createdAt-a.p.createdAt).slice(0,limit)
  .map(({p,o})=>({id:p.id,direction:p.direction,correct:o.correct,actual:o.actual,changePct:o.changePct,
   confidence:p.confidence,regime:p.regime||"UNKNOWN",featureVector:p.featureVector||null,
   reason:p.reason,decisiveEvidence:p.decisiveEvidence,upCase:p.upCase,downCase:p.downCase,
   risk:p.risk,invalidation:p.invalidation,referencePrice:p.referencePrice,
   createdAt:p.createdAt,expiresAt:p.expiresAt,observedAt:o.observedAt}));
}
function featureVector(snapshot={}){
 const e=snapshot?.ruleEvidence||{},p=e.spotPriceAction||{},ranges=e.entryHorizons?.ranges||{};
 const tf=e.timeframes||{},votes=e.microstructure?.votes||{},trends=Object.values(tf).filter(x=>x?.available===true);
 const values={trendScore:e.trendScore,oneMinuteBps:p.oneMinuteBps,threeMinuteBps:p.threeMinuteBps,
  fiveMinuteBps:p.fiveMinuteBps,hourPosition:ranges["60m"]?.position,dayPosition:ranges["24h"]?.position,
  upFrames:trends.filter(x=>x.trend==="UP").length,downFrames:trends.filter(x=>x.trend==="DOWN").length,
  bullVotes:Object.values(votes).filter(x=>x==="UP").length,bearVotes:Object.values(votes).filter(x=>x==="DOWN").length};
 return Object.fromEntries(Object.entries(values).map(([k,v])=>[k,finite(v)?round(v,5):null]));
}
function marketRegime(v){
 if(!v)return "UNKNOWN";const up=Number(v.upFrames)||0,down=Number(v.downFrames)||0;
 if(up+down<3)return "UNKNOWN";if(up-down>=2)return "BULL_TREND";
 if(down-up>=2)return "BEAR_TREND";return "MIXED";
}
function similarity(a,b,ra,rb){
 if(!a||!b)return null;
 const scales={trendScore:1,oneMinuteBps:20,threeMinuteBps:30,fiveMinuteBps:50,
  hourPosition:1,dayPosition:1,upFrames:6,downFrames:6,bullVotes:4,bearVotes:4};
 let total=0,count=0;
 for(const [k,scale] of Object.entries(scales))if(finite(a[k])&&finite(b[k])){total+=Math.min(1,Math.abs(a[k]-b[k])/scale);count++;}
 if(!count)return null;
 return round(Math.max(0,Math.min(100,(1-total/count+(ra!=="UNKNOWN"&&ra===rb?0.08:0))*100)),1);
}
function similarCases(rows,snapshot,asOf,limit=8){
 const v=featureVector(snapshot),regime=marketRegime(v);
 return completedCases(rows,asOf,200).map(x=>({...x,similarityPct:similarity(v,x.featureVector,regime,x.regime)}))
  .filter(x=>x.similarityPct!==null).sort((a,b)=>b.similarityPct-a.similarityPct||b.createdAt-a.createdAt).slice(0,limit);
}

function profile(cases){
  const decided=cases.filter(x=>x.direction==="UP"||x.direction==="DOWN");
  const metric=a=>{const hits=a.filter(x=>x.correct===true).length;return {samples:a.length,hits,accuracyPct:a.length?round(hits*100/a.length,2):null};};
  const byDirection={},groups={};
  for(const side of ["UP","DOWN"])byDirection[side]=metric(decided.filter(x=>x.direction===side));
  for(const x of decided)(groups[x.regime||"UNKNOWN"]??=[]).push(x);
  const byRegime=Object.fromEntries(Object.entries(groups).map(([k,v])=>[k,{...metric(v),
    byDirection:Object.fromEntries(["UP","DOWN"].map(side=>[side,metric(v.filter(x=>x.direction===side))]))}]));
  const keys=["oneMinuteBps","threeMinuteBps","fiveMinuteBps","trendScore","netFrames","netVotes"];
  const featureDirectionalAgreement=Object.fromEntries(keys.map(key=>{
    const a=decided.map(x=>({x,v:key==="netFrames"?(x.featureVector?.upFrames??0)-(x.featureVector?.downFrames??0):
      key==="netVotes"?(x.featureVector?.bullVotes??0)-(x.featureVector?.bearVotes??0):x.featureVector?.[key]}))
      .filter(z=>finite(z.v)&&z.v!==0);
    const hits=a.filter(z=>(z.v>0)===(z.x.actual==="UP")).length;
    return [key,{samples:a.length,matches:hits,agreementPct:a.length?round(hits*100/a.length,2):null}];
  }));
  const hits=decided.filter(x=>x.correct===true).length;
  return {samples:decided.length,hits,accuracyPct:decided.length?round(hits*100/decided.length,2):null,
    coveragePct:cases.length?round(decided.length*100/cases.length,2):null,byDirection,byRegime,featureDirectionalAgreement};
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
  let rows=readJournal(file),busy=false,settling=false,lastError=null,lastCallAt=null,lastWriteAt=rows.reduce((max,row)=>{const at=[row.recordedAt,row.lockedAt,row.at,row.createdAt].find(finite);return at?Math.max(max,at):max;},0)||null;
  const append=row=>{appendJournal(file,row);rows.push(row);lastWriteAt=clock();};
  const stats=()=>{
    const preds=rows.filter(x=>x.kind==="PREDICTION").sort((a,b)=>a.createdAt-b.createdAt);
    const outcomes=new Map(rows.filter(x=>x.kind==="OUTCOME").map(x=>[x.predictionId,x]));
    const settled=preds.map(p=>({p,o:outcomes.get(p.id)})).filter(x=>x.o).sort((a,b)=>a.p.createdAt-b.p.createdAt);
    const decided=settled.filter(x=>x.p.direction==="UP"||x.p.direction==="DOWN");
    const metric=a=>{const d=a.filter(x=>["UP","DOWN"].includes(x.p.direction)),hits=d.filter(x=>x.o.correct===true).length;
      return {settled:a.length,decided:d.length,hits,accuracyPct:d.length?round(hits*100/d.length,2):null,
       coveragePct:a.length?round(d.length*100/a.length,2):null};};
    const byDirection={};
    for(const side of ["UP","DOWN"]){const a=decided.filter(x=>x.p.direction===side),hits=a.filter(x=>x.o.correct===true).length;
      byDirection[side]={samples:a.length,hits,accuracyPct:a.length?round(hits*100/a.length,2):null};}
    const bounds=[["0-50",0,.5],["50-60",.5,.6],["60-70",.6,.7],["70-80",.7,.8],["80-90",.8,.9],["90-100",.9,1.000001]];
    const confidenceBuckets=bounds.map(([label,min,max])=>{const a=decided.filter(x=>finite(x.p.confidence)&&x.p.confidence>=min&&x.p.confidence<max);
      const hits=a.filter(x=>x.o.correct===true).length;return {label,samples:a.length,hits,
       accuracyPct:a.length?round(hits*100/a.length,2):null,
       averageConfidencePct:a.length?round(a.reduce((n,x)=>n+x.p.confidence,0)*100/a.length,2):null};});
    const rolling={};for(const n of [20,50,100])rolling[String(n)]=metric(settled.slice(-n));
    const regimes={};for(const x of decided)(regimes[x.p.regime||"UNKNOWN"]??=[]).push(x);
    const byRegime=Object.fromEntries(Object.entries(regimes).map(([k,v])=>[k,{...metric(v),
      byDirection:Object.fromEntries(["UP","DOWN"].map(side=>[side,metric(v.filter(x=>x.p.direction===side))]))}]));
    const calibrationRows=decided.filter(x=>x.o.actual==="UP"||x.o.actual==="DOWN");
    const brierValues=calibrationRows.filter(x=>finite(x.p.confidence)).map(x=>{
      const pUp=x.p.direction==="UP"?x.p.confidence:1-x.p.confidence;
      return (pUp-(x.o.actual==="UP"?1:0))**2;
    });
    const brierScore=brierValues.length?round(brierValues.reduce((a,b)=>a+b,0)/brierValues.length,5):null;
    const expectedCalibrationError=decided.length?round(confidenceBuckets.reduce((sum,b)=>{
      if(!b.samples||b.accuracyPct===null||b.averageConfidencePct===null)return sum;
      return sum+(b.samples/decided.length)*Math.abs(b.averageConfidencePct-b.accuracyPct);
    },0),2):null;
    const previous20=metric(decided.slice(-40,-20)),recent20=metric(decided.slice(-20));
    const recentVsPrevious20=previous20.decided>=20&&recent20.decided>=20?
      {previous:previous20,recent:recent20,deltaAccuracyPct:round(recent20.accuracyPct-previous20.accuracyPct,2)}:null;
    const keys=["oneMinuteBps","threeMinuteBps","fiveMinuteBps","trendScore","netFrames","netVotes"];
    const featureDirectionalAgreement=Object.fromEntries(keys.map(key=>{
      const a=decided.map(x=>({x,v:key==="netFrames"?(x.p.featureVector?.upFrames??0)-(x.p.featureVector?.downFrames??0):
        key==="netVotes"?(x.p.featureVector?.bullVotes??0)-(x.p.featureVector?.bearVotes??0):x.p.featureVector?.[key]}))
        .filter(z=>finite(z.v)&&z.v!==0);
      const hits=a.filter(z=>(z.v>0)===(z.x.o.actual==="UP")).length;
      return [key,{samples:a.length,matches:hits,agreementPct:a.length?round(hits*100/a.length,2):null}];
    }));
    const ruleRows=rows.filter(x=>x.kind==="RULE_COMPARISON"&&x.ruleDirection);
    const comparable=ruleRows.map(r=>({r,o:outcomes.get(r.predictionId)})).filter(x=>x.o);
    const ruleDecided=comparable.filter(x=>["UP","DOWN"].includes(x.r.ruleDirection));
    const ruleHits=ruleDecided.filter(x=>x.r.ruleDirection===x.o.actual).length;
    const agree=comparable.filter(x=>x.r.aiDirection===x.r.ruleDirection);
    const conflict=comparable.filter(x=>x.r.aiDirection!==x.r.ruleDirection);
    const recommendations=[];
    if(settled.length<30)recommendations.push({code:"COLLECT_MORE_SAMPLES",priority:"HIGH",message:"已结算样本少于30轮，暂不建议调整提示词或决策参数。"});
    if(byDirection.UP.samples>=10&&byDirection.DOWN.samples>=10&&Math.abs(byDirection.UP.accuracyPct-byDirection.DOWN.accuracyPct)>=15)
      recommendations.push({code:"DIRECTION_ASYMMETRY",priority:"MEDIUM",message:"多空表现差异较大，建议按市场环境复核弱势方向错误案例。"});
    const high=confidenceBuckets.filter(x=>x.label==="80-90"||x.label==="90-100");
    const highN=high.reduce((n,x)=>n+x.samples,0),highHits=high.reduce((n,x)=>n+x.hits,0);
    if(highN>=10&&highHits/highN<.6)recommendations.push({code:"HIGH_CONFIDENCE_MIS_CALIBRATION",priority:"HIGH",message:"高置信度样本准确率低于60%，建议复核置信度校准；不自动修改模型参数。"});
    if(recentVsPrevious20&&Math.abs(recentVsPrevious20.deltaAccuracyPct)>=20) recommendations.push({code:"ROLLING_ACCURACY_DRIFT",priority:"HIGH",message:"最近20轮与此前20轮准确率变化达到20个百分点，建议按市场环境和多空方向复核近期错误。"});
     if(settled.length>=30&&!recommendations.length)recommendations.push({code:"NO_ACTIONABLE_DRIFT",priority:"LOW",message:"当前未发现达到阈值的明显偏差，继续观察滚动样本。"});
    const hits=decided.filter(x=>x.o.correct===true).length;
    return {predictions:preds.length,settled:settled.length,decided:decided.length,wait:preds.filter(x=>x.direction==="WAIT").length,
      accuracyPct:decided.length?round(hits*100/decided.length,2):null,
      coveragePct:settled.length?round(decided.length*100/settled.length,2):null,byDirection,rolling,confidenceBuckets,byRegime,
       calibration:{samples:brierValues.length,brierScore,expectedCalibrationErrorPct:expectedCalibrationError},recentVsPrevious20,featureDirectionalAgreement,
      up:byDirection.UP,down:byDirection.DOWN,ruleComparisons:ruleRows.length,ruleSettled:ruleDecided.length,
      ruleAccuracyPct:ruleDecided.length?round(ruleHits*100/ruleDecided.length,2):null,
      agreeSamples:ruleRows.filter(x=>x.aiDirection===x.ruleDirection).length,
      conflictSamples:ruleRows.filter(x=>x.aiDirection&&x.aiDirection!==x.ruleDirection).length,
      agreementAccuracyPct:agree.length?round(agree.filter(x=>x.r.aiDirection===x.o.actual).length*100/agree.length,2):null,
      conflictAiAccuracyPct:conflict.length?round(conflict.filter(x=>x.r.aiDirection===x.o.actual).length*100/conflict.length,2):null,
      learningReview:{evaluatedAt:clock(),sampleCount:settled.length,automaticChanges:false,
        status:settled.length<30?"INSUFFICIENT_SAMPLE":"REVIEWED",recommendations},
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
    const vector=featureVector(snapshot),regime=marketRegime(vector),similar=similarCases(rows,snapshot,observedAt,8);
    const model=String(env.EVENT10_AI_MODEL||env.DEEPSEEK_MODEL||"deepseek-flash");
    const key=env.EVENT10_AI_API_KEY||env.DEEPSEEK_API_KEY;
    const base={kind:"PREDICTION",id,windowStart,createdAt:observedAt,expiresAt:observedAt+HORIZON_MS,
      referencePrice:price,referenceSource:"BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY",
      model,promptVersion:"EVENT10_AI_BRAIN_V2",snapshot,ruleDirection,regime,featureVector:vector,
      memoryCaseIds:prior.map(x=>x.id),similarCaseIds:similar.map(x=>x.id),learning,retrievedSimilarCases:similar};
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
      const system="你是BTC十分钟事件合约的独立方向研究AI。必须独立判断UP、DOWN或WAIT，不得把规则引擎方向当成前提；规则方向只作对照，无规则信号也必须独立判断。只用决策时刻及之前的数据和已结算记忆，严禁未来信息。比较多空两边，说明证据、风险和失效条件。历史案例只是描述性记忆，不是模型权重训练。优先分析相似行情案例，区分相似案例与近期案例；样本少降低信心。WAIT有效。不得声称官方结算或盈利。只输出一个JSON对象，字段为direction(UP/DOWN/WAIT)、confidence(0到1)、reason、upCase、downCase、decisiveEvidence、risk、invalidation。每个文本字段用简洁中文，控制在30至80字，不要输出Markdown或额外解释。";
      const body={model,messages:[{role:"system",content:system},{role:"user",content:
        "决策时间："+new Date(observedAt).toISOString()+"\n独立行情快照："+JSON.stringify(snapshot)+
        "\n规则方向（只作对照，可为空）："+String(ruleDirection||"NO_RULE_SIGNAL")+
        "\n严格早于本次决策且已结算的近期记忆："+JSON.stringify(prior)+
        "\n按行情特征检索的相似案例："+JSON.stringify(similar)+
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
    const predictions=rows.filter(x=>x.kind==="PREDICTION").sort((a,b)=>a.createdAt-b.createdAt);
    const outcomes=new Map(rows.filter(x=>x.kind==="OUTCOME").map(x=>[x.predictionId,x]));
    const latest=predictions.at(-1)||null;
    const history=predictions.slice(-20).reverse().map(p=>({id:p.id,direction:p.direction,confidence:p.confidence,
      reason:p.reason,upCase:p.upCase,downCase:p.downCase,decisiveEvidence:p.decisiveEvidence,
      risk:p.risk,invalidation:p.invalidation,createdAt:p.createdAt,expiresAt:p.expiresAt,
      lockedAt:p.lockedAt??null,referencePrice:p.referencePrice,referenceSource:p.referenceSource,
      ruleDirection:p.ruleDirection??null,regime:p.regime||"UNKNOWN",status:p.status,model:p.model,
      promptVersion:p.promptVersion,memoryCaseCount:p.memoryCaseIds?.length??0,
      similarCaseCount:p.similarCaseIds?.length??0,outcome:outcomes.get(p.id)||null}));
    const latestOutcome=latest?outcomes.get(latest.id)||null:null;
    let journalBytes=null;try{journalBytes=fs.statSync(file).size;}catch{}
    const completed=completedCases(rows,clock(),10000),allStats=stats();
    const similar=latest?.snapshot?similarCases(rows,latest.snapshot,latest.createdAt,8):[];
    const pending=predictions.filter(p=>!outcomes.has(p.id));
    return {enabled:true,provider:"DeepSeek",model:String(env.EVENT10_AI_MODEL||env.DEEPSEEK_MODEL||"deepseek-flash"),
      configured:!!(env.EVENT10_AI_API_KEY||env.DEEPSEEK_API_KEY),busy,lastError,lastCallAt,
      latest:latest?{id:latest.id,direction:latest.direction,confidence:latest.confidence,
        ruleDirection:latest.ruleDirection??null,reason:latest.reason,upCase:latest.upCase,downCase:latest.downCase,
        decisiveEvidence:latest.decisiveEvidence,risk:latest.risk,invalidation:latest.invalidation,
        createdAt:latest.createdAt,expiresAt:latest.expiresAt,lockedAt:latest.lockedAt??null,
        referencePrice:latest.referencePrice,referenceSource:latest.referenceSource,regime:latest.regime||"UNKNOWN",
        memoryCaseCount:latest.memoryCaseIds?.length??0,similarCaseCount:latest.similarCaseIds?.length??0,
        status:latest.status,outcome:latestOutcome}:null,
      history,stats:allStats,
      memory:{journalRecords:rows.length,journalBytes,lastWriteAt,settledCases:completed.length,
        recentCasesProvided:24,similarCasesRetrieved:similar.length,
        lastPredictionMemoryCases:latest?.memoryCaseIds?.length??0,
        lastPredictionSimilarCases:latest?.similarCaseIds?.length??0,pendingSettlementCount:pending.length,
        oldestPredictionAt:predictions[0]?.createdAt??null,newestPredictionAt:latest?.createdAt??null,
        retrieval:"RECENT_SETTLED_24_PLUS_FEATURE_SIMILARITY_TOP8",profile:profile(completed),
        learningReview:allStats.learningReview,automaticModelOrPromptChanges:false},
      officialEventContractResultsAvailable:false,realOrderPlaced:false};
  }
  return {predict,settleExpired,recordRuleComparison,recordRuleDirection,status};
}
