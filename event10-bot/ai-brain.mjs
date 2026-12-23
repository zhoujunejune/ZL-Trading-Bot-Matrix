// Independent EVENT10 AI decision brain. Research-only; never submits orders.
import fs from "node:fs";
import path from "node:path";

const HORIZON_MS=600_000;
const validDirection=x=>x==="UP"||x==="DOWN";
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
 const tf=e.timeframes||{},votes=e.microstructure?.votes||{};
 const fast=["1m","2m","5m"],context=["10m","15m","30m"];
 const trend=k=>tf[k]?.available===true?tf[k].trend:null;
 const count=(keys,side)=>keys.filter(k=>trend(k)===side).length;
 const fastUp=count(fast,"UP"),fastDown=count(fast,"DOWN");
 const contextUp=count(context,"UP"),contextDown=count(context,"DOWN");
 const fastKnown=fast.filter(k=>trend(k)==="UP"||trend(k)==="DOWN").length;
 const contextKnown=context.filter(k=>trend(k)==="UP"||trend(k)==="DOWN").length;
 const fastNet=fastUp-fastDown,contextNet=contextUp-contextDown;
 const one=p.oneMinuteBps,three=p.threeMinuteBps,five=p.fiveMinuteBps;
 const ema1=e.emaEntry?.["1m"]||{},ema2=e.emaEntry?.["2m"]||{};
 const fadeUp=finite(one)&&finite(five)&&five>0&&one<five;
 const fadeDown=finite(one)&&finite(five)&&five<0&&one>five;
 const values={
  trendScore:e.trendScore,oneMinuteBps:one,threeMinuteBps:three,fiveMinuteBps:five,
  hourPosition:ranges["60m"]?.position,dayPosition:ranges["24h"]?.position,
  upFrames:count(["1m","2m","5m","10m","15m","30m"],"UP"),
  downFrames:count(["1m","2m","5m","10m","15m","30m"],"DOWN"),
  fastFramesAvailable:fastKnown,contextFramesAvailable:contextKnown,
  fastUpFrames:fastUp,fastDownFrames:fastDown,contextUpFrames:contextUp,contextDownFrames:contextDown,
  netFastFrames:fastNet,netContextFrames:contextNet,
  fastVsContextConflict:fastKnown>0&&contextKnown>0&&fastNet!==0&&contextNet!==0&&fastNet*contextNet<0?1:0,
  momentumDivergenceBps:finite(one)&&finite(five)?round(one-five,5):null,
  bullMomentumFadeCandidate:fadeUp?1:0,bearMomentumFadeCandidate:fadeDown?1:0,
  ema1AccelerationBps:ema1.ema9AccelerationBps,ema2SlopeBps:ema2.ema9SlopeBps,
  bullVotes:Object.values(votes).filter(x=>x==="UP").length,
  bearVotes:Object.values(votes).filter(x=>x==="DOWN").length
 };
 return Object.fromEntries(Object.entries(values).map(([k,v])=>[k,finite(v)?round(v,5):null]));
}
function forcedDirection(snapshot={},ruleDirection=null,history=[]){
 const v=featureVector(snapshot),p=snapshot?.ruleEvidence?.spotPriceAction||{};
 let score=0,parts=[];
 const context=(Number(v.contextUpFrames)||0)-(Number(v.contextDownFrames)||0);
 const fast=(Number(v.fastUpFrames)||0)-(Number(v.fastDownFrames)||0);
 if(context){score+=context*2.4;parts.push("背景周期"+(context>0?"偏多":"偏空"));}
 if(fast){score+=fast*.8;parts.push("短周期"+(fast>0?"偏多":"偏空"));}
 for(const [k,w] of [["oneMinuteBps",.035],["threeMinuteBps",.045],["fiveMinuteBps",.025]])
  if(finite(p[k])){score+=Math.max(-3,Math.min(3,p[k]*w));if(Math.abs(p[k])>=1)parts.push(k+"动量"+(p[k]>0?"向上":"向下"));}
 score+=(Number(v.bullVotes)||0)*.35-(Number(v.bearVotes)||0)*.35;
 if(finite(v.trendScore))score+=Math.max(-2,Math.min(2,v.trendScore*2));
 let side=score>0?"UP":score<0?"DOWN":null,source="MULTI_FACTOR_FORCED_FALLBACK";
 if(!side&&["UP","DOWN"].includes(ruleDirection)){side=ruleDirection;source="RULE_DIRECTION_EMERGENCY_FALLBACK";}
 if(!side){
  const wins={UP:0,DOWN:0},n={UP:0,DOWN:0};
  for(const x of history.filter(x=>["UP","DOWN"].includes(x.direction)).slice(-30)){
   if(!x.outcome||typeof x.outcome.correct!=="boolean")continue;n[x.direction]++;if(x.outcome.correct)wins[x.direction]++;
  }
  if(n.UP>=3||n.DOWN>=3){side=wins.UP/Math.max(1,n.UP)>=wins.DOWN/Math.max(1,n.DOWN)?"UP":"DOWN";source="HISTORICAL_SIDE_TIEBREAK";}
 }
 if(!side){side="UP";source="DETERMINISTIC_TIEBREAK_LOW_CONFIDENCE";}
 const confidence=source==="DETERMINISTIC_TIEBREAK_LOW_CONFIDENCE"?.05:
  source==="RULE_DIRECTION_EMERGENCY_FALLBACK"?.12:Math.max(.08,Math.min(.35,.08+Math.min(1,Math.abs(score)/5)*.27));
 return {direction:side,confidence:round(confidence,3),source,
  reason:"系统强制输出"+(side==="UP"?"看涨":"看跌")+"；"+(parts.join("、")||"当前方向证据不足")+"。本轮未完成可靠AI判断，置信度已下调。",
  upCase:"上行证据："+(parts.join("、")||"缺少明确上行确认")+"；该方向仅为强制输出。",
  downCase:"下行风险需持续监控，若背景周期与短周期转向下行应及时复核。",
  decisiveEvidence:"方向回退来源："+source+"；综合特征分="+round(score,3)+"。",
  risk:"模型服务或方向证据不足，强制方向可能增加错误预测。",
  invalidation:"下一轮取得有效AI分析后重新比较多空证据。"};
}
function marketRegime(v){
 if(!v)return "UNKNOWN";
 // 10m/15m/30m form the context layer; fast 1m/2m/5m signals cannot outvote it.
 if(finite(v.contextFramesAvailable)&&v.contextFramesAvailable>=2){
  const up=Number(v.contextUpFrames)||0,down=Number(v.contextDownFrames)||0;
  if(up-down>=2)return "BULL_TREND";
  if(down-up>=2)return "BEAR_TREND";
  return "MIXED";
 }
 // Backward compatibility for historical journal records without context fields.
 const up=Number(v.upFrames)||0,down=Number(v.downFrames)||0;
 if(up+down<3)return "UNKNOWN";
 if(up-down>=2)return "BULL_TREND";
 if(down-up>=2)return "BEAR_TREND";
 return "MIXED";
}
function similarity(a,b,ra,rb){
 if(!a||!b)return null;
 const scales={trendScore:1,oneMinuteBps:20,threeMinuteBps:30,fiveMinuteBps:50,
  hourPosition:1,dayPosition:1,upFrames:6,downFrames:6,bullVotes:4,bearVotes:4,
  netFastFrames:6,netContextFrames:6,fastVsContextConflict:1,
  momentumDivergenceBps:50,ema1AccelerationBps:4,ema2SlopeBps:4};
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


const FAILURE_ERROR_TYPES=["TREND_CONTEXT_MISREAD","COUNTERTREND_REVERSAL_MISREAD",
 "MOMENTUM_EXHAUSTION","MULTI_TIMEFRAME_CONFLICT","FALSE_BREAKOUT",
 "VOLATILITY_REGIME_SHIFT","VOLUME_CONFIRMATION_MISSING","ENTRY_TIMING_MISREAD",
 "CONFIDENCE_OVERSTATEMENT","OTHER"];
const FAILURE_TAGS=["BULL_TREND","BEAR_TREND","MIXED","UNKNOWN","COUNTERTREND",
 "HIGH_VOLATILITY","LOW_VOLATILITY","MOMENTUM_FADE","MULTI_TF_CONFLICT","BREAKOUT"];
function parseFailureReview(raw){
 let v;try{v=JSON.parse(raw);}catch{throw Error("AI_FAILURE_REVIEW_INVALID_JSON");}
 if(!FAILURE_ERROR_TYPES.includes(v?.errorType))throw Error("AI_FAILURE_REVIEW_TYPE_INVALID");
 if(!finite(v.confidence)||v.confidence<0||v.confidence>1)throw Error("AI_FAILURE_REVIEW_CONFIDENCE_INVALID");
 for(const k of ["rootCause","correctiveLesson"])
  if(typeof v[k]!=="string"||v[k].trim().length<8)throw Error("AI_FAILURE_REVIEW_FIELD_INVALID_"+k);
 const fallbackFields=[];
 const marketContext=typeof v.marketContext==="string"&&v.marketContext.trim().length>=8?
  v.marketContext:(fallbackFields.push("marketContext"),"当时市场环境描述缺失，需依据保存的预测快照重新核对。");
 const missedEvidence=typeof v.missedEvidence==="string"&&v.missedEvidence.trim().length>=8?
  v.missedEvidence:(fallbackFields.push("missedEvidence"),
   "AI未明确指出具体遗漏证据；下次需对照原始快照检查多周期方向、价格结构、量价动能及反向证据。");
 const checklist=typeof v.nextTimeChecklist==="string"&&v.nextTimeChecklist.trim().length>=8?
  v.nextTimeChecklist:(fallbackFields.push("nextTimeChecklist"),
   "下次复核："+clamp(missedEvidence,96)+"；执行检查："+clamp(v.correctiveLesson,96));
 const tags=Array.isArray(v.applicabilityTags)?v.applicabilityTags.filter(x=>FAILURE_TAGS.includes(x)).slice(0,8):[];
 return {errorType:v.errorType,marketContext:clamp(marketContext,240),rootCause:clamp(v.rootCause,320),
  missedEvidence:clamp(missedEvidence,240),correctiveLesson:clamp(v.correctiveLesson,320),
  nextTimeChecklist:clamp(checklist,240),applicabilityTags:tags,confidence:round(v.confidence,3),fallbackFields};
}
function relevantFailureLessons(rows,snapshot,asOf,limit=5){
 const vector=featureVector(snapshot),regime=marketRegime(vector);
 return rows.filter(x=>x.kind==="FAILURE_LESSON"&&finite(x.createdAt)&&x.createdAt<asOf&&
  finite(x.outcomeObservedAt)&&x.outcomeObservedAt<asOf)
  .map(x=>({...x,similarityPct:similarity(vector,x.featureVector,regime,x.regime)}))
  .filter(x=>x.similarityPct!==null&&x.similarityPct>=45)
  .sort((a,b)=>b.similarityPct-a.similarityPct||b.createdAt-a.createdAt).slice(0,limit);
}
function parseAnswer(raw,requiredLessonIds=[]){
 let v;try{v=JSON.parse(raw);}catch{throw Error("AI_INVALID_JSON");}
 if(!validDirection(v?.direction))throw Error("AI_DIRECTION_INVALID");
 if(!finite(v.confidence)||v.confidence<0||v.confidence>1)throw Error("AI_CONFIDENCE_INVALID");
 for(const k of ["reason","upCase","downCase","decisiveEvidence","risk","invalidation"])
  if(typeof v[k]!=="string"||v[k].trim().length<8)throw Error("AI_FIELD_INVALID_"+k);
 if(!Array.isArray(v.lessonAssessments))throw Error("AI_LESSON_ASSESSMENTS_INVALID");
 const allowed=new Set(requiredLessonIds),seen=new Set();
 const lessonAssessments=v.lessonAssessments.map(x=>{
  if(!x||typeof x.lessonId!=="string"||!allowed.has(x.lessonId)||seen.has(x.lessonId))
   throw Error("AI_LESSON_ASSESSMENT_ID_INVALID");
  if(!["APPLIES","PARTIAL","NOT_APPLICABLE"].includes(x.relevance))
   throw Error("AI_LESSON_RELEVANCE_INVALID");
  if(!["CHANGED_DIRECTION","CHOSE_WAIT","REDUCED_CONFIDENCE","RETAINED_WITH_NEW_EVIDENCE","NOT_APPLICABLE"].includes(x.effect))
   throw Error("AI_LESSON_EFFECT_INVALID");
  if(typeof x.evidenceDifference!=="string"||x.evidenceDifference.trim().length<8)
   throw Error("AI_LESSON_EVIDENCE_INVALID");
  seen.add(x.lessonId);
  return {lessonId:x.lessonId,relevance:x.relevance,effect:x.effect,
   evidenceDifference:clamp(x.evidenceDifference,220)};
 });
 if(seen.size!==allowed.size)throw Error("AI_LESSON_ASSESSMENT_MISSING");
 return {direction:v.direction,confidence:round(v.confidence,3),reason:clamp(v.reason),
  upCase:clamp(v.upCase),downCase:clamp(v.downCase),decisiveEvidence:clamp(v.decisiveEvidence),
  risk:clamp(v.risk),invalidation:clamp(v.invalidation),lessonAssessments};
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
export function createEvent10AIBrain({env=process.env,clock=Date.now,fetcher=fetch}={}){
  const file=String(env.EVENT10_AI_JOURNAL_FILE||"/var/lib/zl-event10/ai-brain-v1.ndjson");
  let rows=readJournal(file),busy=false,settling=false,reviewingFailures=false,lastError=null,lastCallAt=null,lastFailureReviewBatchAt=0,lastWriteAt=rows.reduce((max,row)=>{const at=[row.recordedAt,row.lockedAt,row.at,row.createdAt].find(finite);return at?Math.max(max,at):max;},0)||null;
  const append=row=>{appendJournal(file,row);rows.push(row);lastWriteAt=clock();};
  async function reviewFailure(p,o){
    if(rows.some(x=>x.kind==="FAILURE_LESSON"&&x.predictionId===p.id))return true;
    const attempts=rows.filter(x=>x.kind==="FAILURE_LESSON_ATTEMPT"&&x.predictionId===p.id);
    const latestAttempt=attempts.at(-1);
    const retryableAfterSchemaFix=String(latestAttempt?.error||"").startsWith("AI_FAILURE_REVIEW_FIELD_INVALID_")&&
      ["nextTimeChecklist","missedEvidence","marketContext"].some(k=>latestAttempt.error.endsWith(k));
    if(latestAttempt&&latestAttempt.nextRetryAt>clock()&&!retryableAfterSchemaFix)return false;
    if(attempts.length>=6)return false;
    const key=env.EVENT10_AI_API_KEY||env.DEEPSEEK_API_KEY;
    if(!key){append({kind:"FAILURE_LESSON_ATTEMPT",predictionId:p.id,attemptedAt:clock(),
      nextRetryAt:clock()+600000,error:"DEEPSEEK_KEY_MISSING"});return false;}
    if(reviewingFailures)return false;
    reviewingFailures=true;
    try{
      const model=String(env.EVENT10_AI_MODEL||env.DEEPSEEK_MODEL||"deepseek-flash");
      const previous=completedCases(rows,p.createdAt,8);
      const system="你是BTC十分钟方向预测的失败复盘AI。你的任务是从一笔已经结算的错误预测中提炼可迁移、可检验的经验。必须依据当时快照和预测理由分析，不得使用结算后才出现的信息伪装成当时可知证据。不要简单建议反向，不要把一次失败当成普遍规律。明确区分可观察事实与根因假设。教训必须写成下次遇到相似行情时可执行的检查项。只输出JSON：errorType、marketContext、rootCause、missedEvidence、correctiveLesson、nextTimeChecklist、applicabilityTags、confidence。errorType只能为TREND_CONTEXT_MISREAD、COUNTERTREND_REVERSAL_MISREAD、MOMENTUM_EXHAUSTION、MULTI_TIMEFRAME_CONFLICT、FALSE_BREAKOUT、VOLATILITY_REGIME_SHIFT、VOLUME_CONFIRMATION_MISSING、ENTRY_TIMING_MISREAD、CONFIDENCE_OVERSTATEMENT、OTHER。applicabilityTags只能使用BULL_TREND、BEAR_TREND、MIXED、UNKNOWN、COUNTERTREND、HIGH_VOLATILITY、LOW_VOLATILITY、MOMENTUM_FADE、MULTI_TF_CONFLICT、BREAKOUT。";
      const body={model,messages:[{role:"system",content:system},{role:"user",content:
        "失败预测ID："+p.id+
        "\n方向："+p.direction+"\n置信度："+p.confidence+
        "\n当时市场环境："+String(p.regime||"UNKNOWN")+
        "\n当时特征："+JSON.stringify(p.featureVector||featureVector(p.snapshot))+
        "\n当时完整快照："+JSON.stringify(p.snapshot||{}).slice(0,14000)+
        "\nAI理由："+String(p.reason||"")+
        "\n决定性证据："+String(p.decisiveEvidence||"")+
        "\n上行判断："+String(p.upCase||"")+
        "\n下行判断："+String(p.downCase||"")+
        "\n风险与失效条件："+String(p.risk||"")+"；"+String(p.invalidation||"")+
        "\n十分钟后代理结算："+JSON.stringify({actual:o.actual,changePct:o.changePct,
         source:o.source,officialEventContractResult:o.officialEventContractResult})+
        "\n本次预测之前已经结算的参考案例："+JSON.stringify(previous)+
        "\n请给出最可能的错误归因和下一次复核清单，证据不足时errorType用OTHER并降低confidence。"}],
        response_format:{type:"json_object"},thinking:{type:"disabled"},max_tokens:1600,temperature:0.1};
      const response=await fetcher("https://api.deepseek.com/chat/completions",{method:"POST",
        headers:{"Authorization":"Bearer "+key,"Content-Type":"application/json"},
        signal:AbortSignal.timeout(25000),body:JSON.stringify(body)});
      if(!response.ok)throw Error("FAILURE_REVIEW_HTTP_"+response.status);
      const payload=await response.json(),choice=payload?.choices?.[0];
      if(choice?.finish_reason!=="stop")throw Error("FAILURE_REVIEW_INCOMPLETE");
      const lesson=parseFailureReview(choice?.message?.content||"");
      append({kind:"FAILURE_LESSON",id:"lesson-"+p.id,predictionId:p.id,createdAt:clock(),
        outcomeObservedAt:o.observedAt,failedDirection:p.direction,actual:o.actual,
        confidenceAtFailure:p.confidence,regime:p.regime||"UNKNOWN",
        featureVector:p.featureVector||featureVector(p.snapshot),errorSource:o.source,
        officialEventContractResult:false,...lesson,status:"ACTIVE_HYPOTHESIS",
        validation:{applicableExposures:0,correctAfterUse:0,repeatFailures:0}});
      return true;
    }catch(e){
      append({kind:"FAILURE_LESSON_ATTEMPT",predictionId:p.id,attemptedAt:clock(),
        nextRetryAt:clock()+600000,error:clamp(e?.message,180)});
      lastError=clamp("FAILURE_REVIEW_"+(e?.message||"UNKNOWN"),180);
      return false;
    }finally{reviewingFailures=false;}
  }
  async function reviewPendingFailures(asOf=clock(),limit=2){
    const now=clock();
    if(now-lastFailureReviewBatchAt<30000)return 0;
    lastFailureReviewBatchAt=now;
    const outcomes=new Map(rows.filter(x=>x.kind==="OUTCOME"&&finite(x.observedAt)&&x.observedAt<asOf&&
      (!finite(x.recordedAt)||x.recordedAt<asOf)).map(x=>[x.predictionId,x]));
    const pending=rows.filter(x=>x.kind==="PREDICTION"&&
      (x.direction==="UP"||x.direction==="DOWN")).filter(p=>{
        const o=outcomes.get(p.id);
        const attempts=rows.filter(a=>a.kind==="FAILURE_LESSON_ATTEMPT"&&a.predictionId===p.id);
        const latestAttempt=attempts.at(-1);
        return o&&o.correct===false&&finite(p.createdAt)&&p.createdAt<asOf&&
          !rows.some(l=>l.kind==="FAILURE_LESSON"&&l.predictionId===p.id)&&
          attempts.length<6&&(!latestAttempt||latestAttempt.nextRetryAt<=now||
            String(latestAttempt.error||"").startsWith("AI_FAILURE_REVIEW_FIELD_INVALID_")&&
            ["nextTimeChecklist","missedEvidence","marketContext"].some(k=>latestAttempt.error.endsWith(k)));
      }).sort((a,b)=>a.createdAt-b.createdAt).slice(0,limit);
    let reviewed=0;
    for(const p of pending){if(await reviewFailure(p,outcomes.get(p.id)))reviewed++;}
    return reviewed;
  }
  const failureLearningStats=(predictions,outcomes)=>{
    const lessons=rows.filter(x=>x.kind==="FAILURE_LESSON");
    const pending=predictions.filter(p=>(p.direction==="UP"||p.direction==="DOWN")&&
      outcomes.get(p.id)?.correct===false&&!lessons.some(l=>l.predictionId===p.id));
    const summaries=lessons.map(lesson=>{
      const exposures=predictions.flatMap(p=>(p.retrievedLessonIds||[]).includes(lesson.id)?
        (p.lessonAssessments||[]).filter(a=>a.lessonId===lesson.id).map(a=>({p,a,o:outcomes.get(p.id)})):[ ]);
      const applicable=exposures.filter(x=>x.a.relevance==="APPLIES"||x.a.relevance==="PARTIAL");
      const applied=applicable.filter(x=>x.a.effect!=="NOT_APPLICABLE");
      const settledApplied=applied.filter(x=>x.o);
      const correctAfterUse=settledApplied.filter(x=>x.o.correct===true).length;
      const repeatFailures=settledApplied.filter(x=>x.o.correct===false&&
        x.p.direction===lesson.failedDirection&&
        similarity(x.p.featureVector,lesson.featureVector,x.p.regime||"UNKNOWN",lesson.regime||"UNKNOWN")>=60).length;
      return {id:lesson.id,errorType:lesson.errorType,failedDirection:lesson.failedDirection,
        regime:lesson.regime,similarityContext:lesson.applicabilityTags,rootCause:lesson.rootCause,
        marketContext:lesson.marketContext,missedEvidence:lesson.missedEvidence,
        correctiveLesson:lesson.correctiveLesson,nextTimeChecklist:lesson.nextTimeChecklist,
        fallbackFields:lesson.fallbackFields||[],confidence:lesson.confidence,createdAt:lesson.createdAt,
        applicableExposures:applicable.length,
        appliedExposures:applied.length,settledAfterUse:settledApplied.length,
        correctAfterUse,repeatFailureCount:repeatFailures,
        accuracyAfterUse:settledApplied.length?round(correctAfterUse*100/settledApplied.length,2):null,
        repeatFailureRatePct:settledApplied.length?round(repeatFailures*100/settledApplied.length,2):null,
        validated:settledApplied.length>=5};
    }).sort((a,b)=>b.createdAt-a.createdAt).slice(0,12);
    const allApplied=summaries.reduce((n,x)=>n+x.settledAfterUse,0);
    const correct=summaries.reduce((n,x)=>n+x.correctAfterUse,0);
    const repeated=summaries.reduce((n,x)=>n+x.repeatFailureCount,0);
    return {lessonsStored:lessons.length,failedPredictionsPendingReview:pending.length,
      lessonsWithFollowupSamples:summaries.filter(x=>x.settledAfterUse>0).length,
      followupSamples:allApplied,correctAfterUse:correct,
      accuracyAfterLessonUsePct:allApplied?round(correct*100/allApplied,2):null,
      similarFailureRepeats:repeated,
      repeatFailureRatePct:allApplied?round(repeated*100/allApplied,2):null,
      validationRule:"每条经验至少5个适用且已结算的后续样本，才标记validated；这是观察性指标，不证明因果。",
      lessons:summaries};
  };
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
    const hits=decided.filter(x=>x.o.correct===true).length;
    const accuracyPct=decided.length?round(hits*100/decided.length,2):null;
    const sideSamples=[byDirection.UP.samples,byDirection.DOWN.samples].filter(n=>n>0);
    const sideSkew=sideSamples.length===2?Math.max(...sideSamples)/Math.min(...sideSamples):null;
    const waitSettled=settled.filter(x=>x.p.direction==="WAIT"&&finite(x.o.changePct));
    const waitAbs=waitSettled.map(x=>Math.abs(x.o.changePct));
    const waitMeanAbsChangePct=waitAbs.length?round(waitAbs.reduce((a,b)=>a+b,0)/waitAbs.length,5):null;
    const waitMaterialMoves=waitSettled.filter(x=>Math.abs(x.o.changePct)>=0.05).length;
    const directionMetric=a=>{const wins=a.filter(x=>x.o.correct===true).length;return {
      samples:a.length,wins,losses:a.length-wins,accuracyPct:a.length?round(wins*100/a.length,2):null};};
    const prior10=directionMetric(decided.slice(-20,-10)),recent10=directionMetric(decided.slice(-10));
    const rolling10=prior10.samples>=5&&recent10.samples>=5?
      {previous:prior10,recent:recent10,deltaAccuracyPct:round(recent10.accuracyPct-prior10.accuracyPct,2)}:null;
    const avgConfidence=decided.filter(x=>finite(x.p.confidence));
    const averageConfidencePct=avgConfidence.length?round(avgConfidence.reduce((n,x)=>n+x.p.confidence,0)*100/avgConfidence.length,2):null;
    if(settled.length<30)recommendations.push({code:"COLLECT_MORE_SAMPLES",priority:"HIGH",message:"已结算样本不足30轮；所有策略改动必须先影子验证，不得凭小样本直接调参。"});
    if(decided.length>=12&&accuracyPct<45)recommendations.push({code:"LOW_DIRECTION_ACCURACY",priority:"CRITICAL",message:"累计方向准确率低于45%；逐条复核错误案例，先识别行情环境和证据冲突，不得机械反向。"});
    if(sideSkew!==null&&Math.min(...sideSamples)>=3&&sideSkew>=3)
      recommendations.push({code:"DIRECTION_SAMPLE_IMBALANCE",priority:"HIGH",message:"多空预测样本比例达到3:1以上；检查是否把近期方向频率误当成方向证据，不能为了平衡而强行反向。"});
    if(waitSettled.length>=8&&waitMeanAbsChangePct>=0.08&&waitMaterialMoves/waitSettled.length>=0.5)
      recommendations.push({code:"WAIT_OPPORTUNITY_COST",priority:"HIGH",message:"WAIT结算样本中有较多轮次出现明显价格变化；复核观望触发条件，区分无优势观望与冲突行情中的可交易机会。"});
    const high=confidenceBuckets.filter(x=>x.label==="80-90"||x.label==="90-100");
    const highN=high.reduce((n,x)=>n+x.samples,0),highHits=high.reduce((n,x)=>n+x.hits,0);
    if(highN>=8&&highHits/highN<.6)recommendations.push({code:"HIGH_CONFIDENCE_MIS_CALIBRATION",priority:"HIGH",message:"高置信度样本准确率低于60%，降低过度自信并检查错误证据。"});
    if(averageConfidencePct!==null&&decided.length>=12&&averageConfidencePct-accuracyPct>=10)
      recommendations.push({code:"CONFIDENCE_OVERSTATEMENT",priority:"HIGH",message:"平均置信度比实际准确率高至少10个百分点；置信度必须反映历史校准，不得把表达确定性当成预测优势。"});
    if(rolling10&&rolling10.deltaAccuracyPct<=-25)
      recommendations.push({code:"RECENT_PERFORMANCE_DEGRADATION",priority:"CRITICAL",message:"最近方向预测表现较此前10轮明显下降；优先检查近期失败案例和市场环境变化。"});
    if(recentVsPrevious20&&recentVsPrevious20.deltaAccuracyPct<=-20)
      recommendations.push({code:"ROLLING_ACCURACY_DRIFT",priority:"HIGH",message:"最近20个方向样本准确率较此前20个明显下降，触发错误归因和影子对照。"});
    if(settled.length>=30&&!recommendations.length)recommendations.push({code:"NO_ACTIONABLE_DRIFT",priority:"LOW",message:"当前未触发预设退化阈值，仍需持续观察，不代表模型已经有效。"});
    const diagnostic={directionSamples:decided.length,accuracyPct,averageConfidencePct,
      byDirection,sideSampleRatio:sideSkew===null?null:round(sideSkew,2),
      waitSettledSamples:waitSettled.length,waitMeanAbsChangePct,waitMovesAtLeast0_05Pct:waitMaterialMoves,
      rolling10,failedCases:decided.filter(x=>x.o.correct===false).slice(-8).map(x=>({
        direction:x.p.direction,actual:x.o.actual,confidence:x.p.confidence,regime:x.p.regime||"UNKNOWN",
        changePct:x.o.changePct,reason:clamp(x.p.reason,240),decisiveEvidence:clamp(x.p.decisiveEvidence,180)}))};
    const failureLearning=failureLearningStats(preds,outcomes);
    return {predictions:preds.length,settled:settled.length,decided:decided.length,wait:preds.filter(x=>x.direction==="WAIT").length,
      failureLearning,
      accuracyPct,coveragePct:settled.length?round(decided.length*100/settled.length,2):null,
      byDirection,rolling,rolling10,confidenceBuckets,byRegime,waitOpportunityCost:{
        settledSamples:waitSettled.length,meanAbsoluteChangePct:waitMeanAbsChangePct,
        movesAtLeast0_05Pct:waitMaterialMoves},diagnostic,
       calibration:{samples:brierValues.length,brierScore,expectedCalibrationErrorPct:expectedCalibrationError},recentVsPrevious20,featureDirectionalAgreement,
      up:byDirection.UP,down:byDirection.DOWN,ruleComparisons:ruleRows.length,ruleSettled:ruleDecided.length,
      ruleAccuracyPct:ruleDecided.length?round(ruleHits*100/ruleDecided.length,2):null,
      agreeSamples:ruleRows.filter(x=>x.aiDirection===x.ruleDirection).length,
      conflictSamples:ruleRows.filter(x=>x.aiDirection&&x.aiDirection!==x.ruleDirection).length,
      agreementAccuracyPct:agree.length?round(agree.filter(x=>x.r.aiDirection===x.o.actual).length*100/agree.length,2):null,
      conflictAiAccuracyPct:conflict.length?round(conflict.filter(x=>x.r.aiDirection===x.o.actual).length*100/conflict.length,2):null,
      learningReview:{evaluatedAt:clock(),sampleCount:settled.length,directionSampleCount:decided.length,
        automaticChanges:false,status:recommendations.some(x=>x.priority==="CRITICAL")?"DEGRADED":
          settled.length<30?"INSUFFICIENT_SAMPLE":"REVIEWED",diagnostic,recommendations},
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
    await reviewPendingFailures(observedAt,2);
    const windowStart=observedAt;
    const id="ai10-"+observedAt;
    const prior=completedCases(rows,observedAt,24),learning=profile(prior);
    const vector=featureVector(snapshot),regime=marketRegime(vector),similar=similarCases(rows,snapshot,observedAt,8);
    const lessons=relevantFailureLessons(rows,snapshot,observedAt,5).map(x=>({id:x.id,errorType:x.errorType,
      failedDirection:x.failedDirection,actual:x.actual,regime:x.regime,similarityPct:x.similarityPct,
      rootCause:x.rootCause,missedEvidence:x.missedEvidence,correctiveLesson:x.correctiveLesson,
      nextTimeChecklist:x.nextTimeChecklist,applicabilityTags:x.applicabilityTags,confidence:x.confidence}));
    const model=String(env.EVENT10_AI_MODEL||env.DEEPSEEK_MODEL||"deepseek-flash");
    const key=env.EVENT10_AI_API_KEY||env.DEEPSEEK_API_KEY;
    const base={kind:"PREDICTION",id,windowStart,createdAt:observedAt,expiresAt:observedAt+HORIZON_MS,
      referencePrice:price,referenceSource:"BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY",
      model,promptVersion:"EVENT10_AI_BRAIN_V4_CONTEXT_AND_CALIBRATION",snapshot,ruleDirection,regime,featureVector:vector,
      memoryCaseIds:prior.map(x=>x.id),similarCaseIds:similar.map(x=>x.id),learning,retrievedSimilarCases:similar,
      retrievedLessonIds:lessons.map(x=>x.id),retrievedFailureLessons:lessons};
    if(!key){
      const fallback=forcedDirection(snapshot,ruleDirection,rows.filter(x=>x.kind==="PREDICTION").map(p=>({...p,outcome:rows.find(o=>o.kind==="OUTCOME"&&o.predictionId===p.id)})));
      const result={...base,...fallback,status:"FORCED_DIRECTION_NO_KEY",forcedDirection:true};
      append(result);lastError="DEEPSEEK_KEY_NOT_CONFIGURED";return {status:result.status,prediction:result};
    }
    if(busy)return {status:"BUSY"};
    busy=true;lastCallAt=clock();
    try{
      const performance=stats();
      const learningContext={review:performance.learningReview,rolling:performance.rolling,
        byDirection:performance.byDirection,byRegime:performance.byRegime,
        confidenceBuckets:performance.confidenceBuckets,
        recentVsPrevious20:performance.recentVsPrevious20,
        featureDirectionalAgreement:performance.featureDirectionalAgreement,
        waitOpportunityCost:performance.waitOpportunityCost,calibration:performance.calibration};
      const failedCases=performance.diagnostic.failedCases;
      const system="你是BTC十分钟事件合约的独立方向研究AI。每轮必须在UP和DOWN中二选一，绝对禁止输出WAIT、HOLD、SKIP或空方向；规则引擎方向只作对照，不得作为正常判断前提。即使证据冲突，也必须比较多空证据并选出相对更可能的一边，同时显著降低置信度、写明风险。只使用决策时刻及之前的行情、已结算记忆和特征，严禁未来信息。\n【多周期证据顺序】先检查数据新鲜度和闭合K线，再分别评估1m/2m/5m短周期与10m/15m/30m背景周期。背景周期用于判断主环境，短周期用于判断入场时机；短周期票数不得简单覆盖背景周期。若两组相反，必须明确标记为多周期冲突，判断是趋势内回撤、反弹，还是已出现结构性反转，不能只凭某一根短K线定方向。\n【动能衰竭与反转】比较1m、3m、5m动量变化、EMA斜率/加速度、最近闭合K线结构、区间位置及主动成交/盘口证据。下跌加速不等于还会继续跌；卖压减弱、价格不再创新低或买方流量转强时，必须认真评估反弹/做多。上涨动能衰减时同理评估回落/做空。动能衰竭候选特征只是提示，不是自动反向信号，必须结合至少两类独立证据。\n【方向决策】同时建立UP和DOWN证据清单，核对支持证据、反证、失效点和未来600秒触发条件。允许在上涨背景里寻找高质量做空，也允许在下跌背景里寻找高质量做多，但逆势方向必须有明确的短周期结构转折证据。即使证据冲突或数据不足也必须输出相对占优的UP或DOWN，不得输出WAIT；若没有清晰优势，选择证据较强的一侧并将置信度降至0.05至0.25，明确说明这是低优势强制方向。\n【置信度校准】必须参考历史置信度分桶、近期滚动准确率、市场环境分组及Brier校准；优先参考与当前方向和环境相近且样本足够的组。样本少于8的分桶只作弱参考，不得假装稳定。历史平均置信度明显高于实际准确率时主动下调置信度；不能把语言确定性当预测优势。\n历史案例只是描述性记忆，不是模型权重训练。必须逐条检查结构化失败教训：判断当前是否真正相似、错误机制是否重现、哪些新证据不同；相似且适用时在lessonAssessments记录APPLIES或PARTIAL及决策影响；不适用时说明具体差异。不得机械反向，不得把单条教训当硬规则；同类错误重复出现时必须明确回应。lessonAssessments对每个lessonId恰好返回一条，字段为lessonId、relevance(APPLIES/PARTIAL/NOT_APPLICABLE)、effect(CHANGED_DIRECTION/REDUCED_CONFIDENCE/RETAINED_WITH_NEW_EVIDENCE/NOT_APPLICABLE)、evidenceDifference。没有教训时返回空数组。新经验只作待验证假设，不得宣称已经证明有效。不得声称官方结算或盈利。只输出一个JSON对象，字段为direction(UP/DOWN，禁止WAIT)、confidence(0到1)、reason、upCase、downCase、decisiveEvidence、risk、invalidation、lessonAssessments。每个文本字段用简洁中文，控制在30至100字，不要输出Markdown或额外解释。";
      const body={model,messages:[{role:"system",content:system},{role:"user",content:
        "决策时间："+new Date(observedAt).toISOString()+"\n独立行情快照："+JSON.stringify(snapshot)+
        "\n多周期结构化特征（背景周期与短周期分开统计，冲突/动能衰竭仅为诊断候选）："+JSON.stringify(vector)+
        "\n规则方向（只作对照，可为空）："+String(ruleDirection||"NO_RULE_SIGNAL")+
        "\n严格早于本次决策且已结算的近期记忆："+JSON.stringify(prior)+
        "\n按行情特征检索的相似案例："+JSON.stringify(similar)+
        "\n结构化失败教训（必须逐条检查并返回lessonAssessments）："+JSON.stringify(lessons)+
        "\n历史统计："+JSON.stringify(learning)+
        "\n生产表现与退化诊断（必须逐项考虑，但不得机械反向）："+JSON.stringify(learningContext)+
        "\n最近失败案例："+JSON.stringify(failedCases)+
        "\n请结合当前证据给出未来600秒方向判断；如历史诊断与当前行情冲突，以当前可验证行情证据为准，并解释冲突。"}],
        response_format:{type:"json_object"},thinking:{type:"disabled"},max_tokens:2048,temperature:0.2};
      const response=await fetcher("https://api.deepseek.com/chat/completions",{method:"POST",
        headers:{"Authorization":"Bearer "+key,"Content-Type":"application/json"},
        signal:AbortSignal.timeout(60000),body:JSON.stringify(body)});
      if(!response.ok)throw Error("DEEPSEEK_HTTP_"+response.status);
      const payload=await response.json(),choice=payload?.choices?.[0];
      if(choice?.finish_reason!=="stop")throw Error("AI_RESPONSE_INCOMPLETE_"+clamp(choice?.finish_reason||"UNKNOWN",32));
      const answer=parseAnswer(choice?.message?.content||"",lessons.map(x=>x.id));
      const prediction={...base,...answer,status:"LOCKED",lockedAt:clock(),
        reasoningTokens:payload?.usage?.completion_tokens_details?.reasoning_tokens??null};
      append(prediction);
      if(ruleDirection==="UP"||ruleDirection==="DOWN")
        append({kind:"RULE_COMPARISON",predictionId:id,at:clock(),aiDirection:answer.direction,ruleDirection});
      lastError=null;return {status:"LOCKED",prediction};
    }catch(e){
      lastError=clamp(e?.name==="TimeoutError"?"DEEPSEEK_TIMEOUT":e?.message,160);
      const directional=forcedDirection(snapshot,ruleDirection,rows.filter(x=>x.kind==="PREDICTION").map(p=>({...p,outcome:rows.find(o=>o.kind==="OUTCOME"&&o.predictionId===p.id)})));
      const fallback={...base,...directional,status:"FORCED_DIRECTION_AI_ERROR",forcedDirection:true,
        risk:"AI调用失败："+lastError+"；"+directional.risk};
      append(fallback);return {status:fallback.status,prediction:fallback};
    }finally{busy=false;}
  }
  async function settleExpired(){
    if(settling)return 0;
    settling=true;
    try{
    const pending=rows.filter(x=>x.kind==="PREDICTION"&&!rows.some(o=>o.kind==="OUTCOME"&&o.predictionId===x.id)&&
      clock()>=x.expiresAt&&clock()<=x.expiresAt+15000);
    if(!pending.length){
      await reviewPendingFailures(clock()+1,2);
      return 0;
    }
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
      await reviewPendingFailures(clock()+1,2);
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
      similarCaseCount:p.similarCaseIds?.length??0,failureLessonCount:p.retrievedLessonIds?.length??0,
      retrievedLessonIds:p.retrievedLessonIds||[],lessonAssessments:p.lessonAssessments||[],
      outcome:outcomes.get(p.id)||null}));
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
        failureLessonCount:latest.retrievedLessonIds?.length??0,retrievedLessonIds:latest.retrievedLessonIds||[],
        lessonAssessments:latest.lessonAssessments||[],status:latest.status,outcome:latestOutcome}:null,
      history,stats:allStats,
      memory:{journalRecords:rows.length,journalBytes,lastWriteAt,settledCases:completed.length,
        recentCasesProvided:24,similarCasesRetrieved:similar.length,
        lastPredictionMemoryCases:latest?.memoryCaseIds?.length??0,
        lastPredictionSimilarCases:latest?.similarCaseIds?.length??0,
        failureLessonRetrieval:"FAILED_CASE_FEATURE_SIMILARITY_TOP5",
        lastPredictionFailureLessons:latest?.retrievedLessonIds?.length??0,
        failureLearning:allStats.failureLearning,pendingSettlementCount:pending.length,
        oldestPredictionAt:predictions[0]?.createdAt??null,newestPredictionAt:latest?.createdAt??null,
        retrieval:"RECENT_SETTLED_24_PLUS_FEATURE_SIMILARITY_TOP8",profile:profile(completed),
        learningReview:allStats.learningReview,automaticModelOrPromptChanges:false,
        failureLearningMode:"POSTMORTEM_LESSON_MEMORY_AND_SIMILAR_CASE_RECALL",
        learnedFromFailures:allStats.failureLearning.lessonsStored},
      officialEventContractResultsAvailable:false,realOrderPlaced:false};
  }
  return {predict,settleExpired,recordRuleComparison,recordRuleDirection,status};
}
