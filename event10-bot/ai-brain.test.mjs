import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {createEvent10AIBrain} from "./ai-brain.mjs";

const answer={direction:"UP",confidence:0.73,reason:"短周期价格动量转强并获得多周期支持。",
  upCase:"一分钟和五分钟价格结构同步改善，买方主动成交占优。",
  downCase:"十五分钟背景仍有压力，若短线动量衰减则可能转为下跌。",
  decisiveEvidence:"最新指数变化为正，短周期均线方向一致且行情时间戳有效。",
  risk:"短线波动可能快速反转，样本量不足以证明长期优势。",
  invalidation:"指数跌破快周期结构低点且主动卖出持续增强时判断失效。",lessonAssessments:[]};
function fixture(t,{now=1_800_000_000_000,fetcher}={}){
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),"event10-ai-"));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  let clock=now;
  const env={DEEPSEEK_API_KEY:"test-key",DEEPSEEK_MODEL:"deepseek-v4-pro",
    EVENT10_AI_JOURNAL_FILE:path.join(dir,"memory.ndjson")};
  return {env,clock:()=>clock,setNow:v=>clock=v,fetcher:fetcher||(async(url,options)=>{
    const body=JSON.parse(options.body);
    assert.equal(body.model,"deepseek-v4-pro");
    assert.match(body.messages[0].content,/每轮必须在UP和DOWN中二选一/);
    assert.deepEqual(body.thinking,{type:"disabled"});
    assert.equal(body.max_tokens,2048);
    return new Response(JSON.stringify({choices:[{finish_reason:"stop",
      message:{content:JSON.stringify(answer)}}],usage:{completion_tokens:400}}),
      {status:200,headers:{"content-type":"application/json"}});
  })};
}
test("AI independently emits a direction with no rule signal and locks one forecast per 10m window",async t=>{
  const x=fixture(t),brain=createEvent10AIBrain(x);
  const result=await brain.predict({snapshot:{price:90000,ema:"up"},price:90000,
    observedAt:x.clock(),ruleDirection:null});
  assert.equal(result.status,"LOCKED");
  assert.equal(result.prediction.direction,"UP");
  assert.equal(result.prediction.ruleDirection,null);
  const second=await brain.predict({snapshot:{price:90100},price:90100,
    observedAt:x.clock()+1000,ruleDirection:"DOWN"});
  assert.equal(second.status,"ALREADY_LOCKED");
  assert.equal(brain.status().stats.predictions,1);
  assert.equal(brain.recordRuleDirection(x.clock()+2000,"DOWN"),true);
  assert.equal(brain.status().stats.ruleComparisons,1);
  x.setNow(x.clock()+600001);
  const next=await brain.predict({snapshot:{price:90200},price:90200,
    observedAt:x.clock(),ruleDirection:"DOWN"});
  assert.equal(next.status,"LOCKED");
  assert.equal(brain.status().stats.predictions,2);
});
test("missing API credentials still records a forced direction",async t=>{
  const x=fixture(t);delete x.env.DEEPSEEK_API_KEY;
  const brain=createEvent10AIBrain(x);
  const result=await brain.predict({snapshot:{price:90000},price:90000,
    observedAt:x.clock(),ruleDirection:"UP"});
  assert.ok(["UP","DOWN"].includes(result.prediction.direction));
  assert.equal(result.prediction.status,"FORCED_DIRECTION_NO_KEY");
  assert.equal(result.prediction.forcedDirection,true);
  assert.ok(result.prediction.confidence<=0.35);
});
test("incomplete AI response still records a forced direction",async t=>{
  const x=fixture(t,{fetcher:async()=>new Response(JSON.stringify({choices:[{
    finish_reason:"length",message:{content:"{}"}}]}),{status:200})});
  const brain=createEvent10AIBrain(x);
  const result=await brain.predict({snapshot:{price:90000},price:90000,
    observedAt:x.clock(),ruleDirection:"DOWN"});
  assert.ok(["UP","DOWN"].includes(result.prediction.direction));
  assert.equal(result.prediction.status,"FORCED_DIRECTION_AI_ERROR");
  assert.equal(result.prediction.forcedDirection,true);
});
test("settlement is frozen at +600s and metrics compare AI and rule on the same proxy outcome",async t=>{
  let current=1_800_000_000_000;
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),"event10-ai-"));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const env={DEEPSEEK_API_KEY:"test-key",DEEPSEEK_MODEL:"deepseek-v4-pro",
    EVENT10_AI_JOURNAL_FILE:path.join(dir,"memory.ndjson")};
  const fetcher=async(url,options)=>url.includes("api.deepseek.com")?
    new Response(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify(answer)}}]}),{status:200}):
    new Response(JSON.stringify({symbol:"BTCUSDT",time:current,indexPrice:"90100"}),{status:200});
  const brain=createEvent10AIBrain({env,clock:()=>current,fetcher});
  const prediction=await brain.predict({snapshot:{},price:90000,observedAt:current,ruleDirection:"DOWN"});
  assert.equal(prediction.prediction.direction,"UP");
  current+=600_100;
  assert.equal(await brain.settleExpired(),1);
  const s=brain.status().stats;
  assert.equal(s.accuracyPct,100);
  assert.equal(s.ruleAccuracyPct,0);
  assert.equal(s.conflictSamples,1);
  assert.equal(s.conflictAiAccuracyPct,100);
  assert.equal(await brain.settleExpired(),0);
});
test("memory retrieval excludes outcomes observed at or after the current decision",async t=>{
  let current=1_800_000_000_000;
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),"event10-ai-"));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const file=path.join(dir,"memory.ndjson");
  const oldPrediction={kind:"PREDICTION",id:"old",windowStart:current-1_200_000,
    createdAt:current-1_200_000,expiresAt:current-600_000,direction:"DOWN",
    referencePrice:90000,model:"deepseek-v4-pro"};
  fs.writeFileSync(file,JSON.stringify(oldPrediction)+"\n"+
    JSON.stringify({kind:"OUTCOME",predictionId:"old",observedAt:current,actual:"UP",correct:false})+"\n");
  let sent="";
  const env={DEEPSEEK_API_KEY:"test-key",DEEPSEEK_MODEL:"deepseek-v4-pro",EVENT10_AI_JOURNAL_FILE:file};
  const fetcher=async(url,options)=>{sent=JSON.parse(options.body).messages[1].content;
    return new Response(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify(answer)}}]}),{status:200});};
  const brain=createEvent10AIBrain({env,clock:()=>current,fetcher});
  await brain.predict({snapshot:{},price:90000,observedAt:current,ruleDirection:null});
  assert.match(sent,/严格早于本次决策且已结算的近期记忆：\[\]/);
});


test("AI status exposes timestamped history, rolling accuracy, calibration and similar-case memory",async t=>{
 let current=1_800_000_000_000;
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),"event10-ai-"));
 t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
 const env={DEEPSEEK_API_KEY:"test-key",DEEPSEEK_MODEL:"deepseek-v4-pro",
  EVENT10_AI_JOURNAL_FILE:path.join(dir,"memory.ndjson")};
 const fetcher=async(url,options)=>{
  if(url.includes("api.deepseek.com"))return new Response(JSON.stringify({
   choices:[{finish_reason:"stop",message:{content:JSON.stringify(answer)}}]}),{status:200});
  return new Response(JSON.stringify({symbol:"BTCUSDT",time:current,indexPrice:"90100"}),{status:200});
 };
 const brain=createEvent10AIBrain({env,clock:()=>current,fetcher});
 const snapshot={ruleEvidence:{trendScore:.5,spotPriceAction:{oneMinuteBps:4,threeMinuteBps:10,fiveMinuteBps:15},
  timeframes:{"1m":{available:true,trend:"UP"},"2m":{available:true,trend:"UP"},
   "5m":{available:true,trend:"UP"},"15m":{available:true,trend:"UP"},
   "30m":{available:true,trend:"UP"}}}};
 const first=await brain.predict({snapshot,price:90000,observedAt:current,ruleDirection:null});
 assert.equal(first.status,"LOCKED");
 current+=600100;
 assert.equal(await brain.settleExpired(),1);
 current+=1;
 const second=await brain.predict({snapshot,price:90100,observedAt:current,ruleDirection:"DOWN"});
 assert.equal(second.status,"LOCKED");
 assert.equal(second.prediction.regime,"BULL_TREND");
 assert.equal(second.prediction.similarCaseIds.length,1);
 const status=brain.status();
 assert.equal(status.history.length,2);
 assert.equal(status.history[0].id,second.prediction.id);
 assert.equal(status.history[0].createdAt,current);
 assert.equal(status.memory.lastPredictionMemoryCases,1);
 assert.equal(status.memory.lastPredictionSimilarCases,1);
 assert.equal(status.stats.accuracyPct,100);
 assert.equal(status.stats.rolling["20"].accuracyPct,100);
 assert.equal(status.stats.byDirection.UP.accuracyPct,100);
 assert.equal(status.stats.confidenceBuckets.find(x=>x.label==="70-80").samples,1);
 assert.equal(status.stats.byRegime.BULL_TREND.decided,1);
 assert.equal(status.stats.learningReview.automaticChanges,false);
 assert.equal(status.memory.automaticModelOrPromptChanges,false);
});


test("learning diagnostics expose Brier calibration, feature agreement and rolling drift without changing the model",async t=>{
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),"event10-ai-"));t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
 let now=1_800_000_000_000;const rows=[];
 for(let i=0;i<40;i++){
  const id="synthetic-"+i,createdAt=now-(40-i)*600_000;
  rows.push({kind:"PREDICTION",id,createdAt,expiresAt:createdAt+600_000,direction:"UP",confidence:.8,regime:"BULL_TREND",
   featureVector:{oneMinuteBps:5,threeMinuteBps:10,fiveMinuteBps:15,trendScore:.5,upFrames:5,downFrames:0,bullVotes:3,bearVotes:0}});
  const correct=i<20;
  rows.push({kind:"OUTCOME",predictionId:id,observedAt:createdAt+600100,recordedAt:createdAt+600200,
   actual:correct?"UP":"DOWN",correct,changePct:correct?.1:-.1,source:"BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY"});
 }
 const file=path.join(dir,"memory.ndjson");fs.writeFileSync(file,rows.map(x=>JSON.stringify(x)).join("\n")+"\n");
 const brain=createEvent10AIBrain({env:{EVENT10_AI_JOURNAL_FILE:file},clock:()=>now}),stats=brain.status().stats;
 assert.equal(stats.calibration.samples,40);assert.equal(stats.calibration.brierScore,.34);
 assert.equal(stats.calibration.expectedCalibrationErrorPct,30);assert.equal(stats.recentVsPrevious20.deltaAccuracyPct,-100);
 assert.equal(stats.featureDirectionalAgreement.oneMinuteBps.agreementPct,50);
 assert.ok(stats.learningReview.recommendations.some(x=>x.code==="ROLLING_ACCURACY_DRIFT"));
 assert.equal(brain.status().memory.automaticModelOrPromptChanges,false);
});

test("AI retries after a failed attempt cooldown instead of locking out the full ten-minute window",async t=>{
  let calls=0;
  const x=fixture(t,{fetcher:async(url,options)=>{
    calls++;
    if(calls===1)return new Response(JSON.stringify({choices:[{finish_reason:"length",message:{content:"{}"}}]}),{status:200});
    return new Response(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify(answer)}}]}),{status:200});
  }});
  const brain=createEvent10AIBrain(x);
  const first=await brain.predict({snapshot:{price:90000},price:90000,observedAt:x.clock(),ruleDirection:null});
  assert.equal(first.status,"FORCED_DIRECTION_AI_ERROR");
  x.setNow(x.clock()+30_000);
  const backoff=await brain.predict({snapshot:{price:90000},price:90000,observedAt:x.clock(),ruleDirection:null});
  assert.equal(backoff.status,"RETRY_BACKOFF");
  x.setNow(x.clock()+30_001);
  const retry=await brain.predict({snapshot:{price:90000},price:90000,observedAt:x.clock(),ruleDirection:null});
  assert.equal(retry.status,"LOCKED");
  assert.equal(retry.prediction.direction,"UP");
  assert.equal(calls,2);
});

test("learning review detects weak accuracy, directional skew and WAIT opportunity cost and feeds the next prompt",async t=>{
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),"event10-ai-"));t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
 let now=1_800_000_000_000;const rows=[];
 for(let i=0;i<18;i++){
  const side=i<3?"UP":"DOWN",correct=[0,3,4,5,6,7,8].includes(i);
  const id="learn-"+i,createdAt=now-(30-i)*600_000;
  rows.push({kind:"PREDICTION",id,createdAt,expiresAt:createdAt+600_000,direction:side,
   confidence:.56,regime:i<9?"MIXED":"BEAR_TREND",reason:"历史预测理由用于诊断失败模式。",
   decisiveEvidence:"历史决定性证据样本。",featureVector:{upFrames:1,downFrames:4}});
  rows.push({kind:"OUTCOME",predictionId:id,observedAt:createdAt+600100,recordedAt:createdAt+600200,
   actual:correct?side:(side==="UP"?"DOWN":"UP"),correct,changePct:correct?.12:-.11,
   source:"BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY"});
 }
 for(let i=0;i<12;i++){
  const id="wait-"+i,createdAt=now-(12-i)*600_000;
  rows.push({kind:"PREDICTION",id,createdAt,expiresAt:createdAt+600_000,direction:"WAIT",confidence:0});
  rows.push({kind:"OUTCOME",predictionId:id,observedAt:createdAt+600100,recordedAt:createdAt+600200,
   actual:i%2?"UP":"DOWN",correct:null,changePct:i%2?.12:-.10,
   source:"BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY"});
 }
 const file=path.join(dir,"memory.ndjson");fs.writeFileSync(file,rows.map(x=>JSON.stringify(x)).join("\n")+"\n");
 let sent="";
 const env={DEEPSEEK_API_KEY:"test-key",DEEPSEEK_MODEL:"deepseek-v4-pro",EVENT10_AI_JOURNAL_FILE:file};
 const fetcher=async(url,options)=>{sent=JSON.parse(options.body).messages[1].content;
  return new Response(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify(answer)}}]}),{status:200});};
 const brain=createEvent10AIBrain({env,clock:()=>now,fetcher});
 const review=brain.status().stats.learningReview;
 const codes=review.recommendations.map(x=>x.code);
 assert.ok(codes.includes("LOW_DIRECTION_ACCURACY"));
 assert.ok(codes.includes("DIRECTION_SAMPLE_IMBALANCE"));
 assert.ok(codes.includes("WAIT_OPPORTUNITY_COST"));
 assert.equal(review.status,"DEGRADED");
 now+=600_001;
 await brain.predict({snapshot:{price:90000},price:90000,observedAt:now,ruleDirection:null});
 assert.match(sent,/生产表现与退化诊断/);
 assert.match(sent,/LOW_DIRECTION_ACCURACY/);
 assert.match(sent,/最近失败案例/);
 assert.equal(brain.status().memory.automaticModelOrPromptChanges,false);
});


test("each settled AI failure creates a structured lesson that is recalled and assessed on a similar next decision",async t=>{
 let current=1_800_000_000_000,settlePrice="89900",reviewCalls=0,forecastPrompts=[];
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),"event10-ai-failure-learning-"));
 t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
 const env={DEEPSEEK_API_KEY:"test-key",DEEPSEEK_MODEL:"deepseek-v4-pro",
  EVENT10_AI_JOURNAL_FILE:path.join(dir,"memory.ndjson")};
 const snapshot={ruleEvidence:{trendScore:.5,
  spotPriceAction:{oneMinuteBps:4,threeMinuteBps:10,fiveMinuteBps:15},
  timeframes:{"1m":{available:true,trend:"UP"},"2m":{available:true,trend:"UP"},
   "5m":{available:true,trend:"UP"},"15m":{available:true,trend:"UP"},
   "30m":{available:true,trend:"UP"}}}};
 const reflection={errorType:"TREND_CONTEXT_MISREAD",marketContext:"多周期上涨环境中出现短线动能减弱。",
  rootCause:"过度放大短时回落，把上涨趋势中的正常整理误判为方向反转。",
  missedEvidence:"十五分钟和三十分钟趋势仍然向上，短周期回落尚未破坏关键结构。",
  correctiveLesson:"短周期回落不能单独推翻高周期趋势，必须先确认结构破坏或反转证据。",
  applicabilityTags:["BULL_TREND","COUNTERTREND"],confidence:.82};
 const fetcher=async(url,options)=>{
  if(url.includes("api.deepseek.com")){
   const body=JSON.parse(options.body);
   if(body.messages[0].content.includes("失败复盘AI")){
    reviewCalls++;
    return new Response(JSON.stringify({choices:[{finish_reason:"stop",
      message:{content:JSON.stringify(reflection)}}]}),{status:200});
   }
   const user=body.messages[1].content;
   forecastPrompts.push(user);
   const line=user.split("\n").find(x=>x.startsWith("结构化失败教训（必须逐条检查并返回lessonAssessments）："));
   const lessons=line?JSON.parse(line.slice(line.indexOf("：")+1)):[];
   const responseAnswer={...answer,lessonAssessments:lessons.map(x=>({lessonId:x.id,
    relevance:"APPLIES",effect:"REDUCED_CONFIDENCE",
    evidenceDifference:"当前多周期趋势仍向上，已额外检查短线回落是否造成关键结构破坏。"}))};
   return new Response(JSON.stringify({choices:[{finish_reason:"stop",
    message:{content:JSON.stringify(responseAnswer)}}]}),{status:200});
  }
  return new Response(JSON.stringify({symbol:"BTCUSDT",time:current,indexPrice:settlePrice}),{status:200});
 };
 const brain=createEvent10AIBrain({env,clock:()=>current,fetcher});
 const first=await brain.predict({snapshot,price:90000,observedAt:current,ruleDirection:null});
 assert.equal(first.status,"LOCKED");
 assert.equal(first.prediction.direction,"UP");
 current+=600100;
 assert.equal(await brain.settleExpired(),1);
 assert.equal(reviewCalls,1);
 const learned=brain.status();
 assert.equal(learned.stats.failureLearning.lessonsStored,1);
 assert.equal(learned.stats.failureLearning.failedPredictionsPendingReview,0);
 assert.equal(learned.memory.failureLessonRetrieval,"FAILED_CASE_FEATURE_SIMILARITY_TOP5");
 const lesson=learned.stats.failureLearning.lessons[0];
 assert.equal(lesson.errorType,"TREND_CONTEXT_MISREAD");
 assert.match(lesson.correctiveLesson,/高周期趋势/);
 assert.match(lesson.nextTimeChecklist,/下次复核/);
 assert.match(lesson.nextTimeChecklist,/关键结构/);
 settlePrice="90000";
 current+=1;
 const second=await brain.predict({snapshot,price:89900,observedAt:current,ruleDirection:null});
 assert.equal(second.status,"LOCKED");
 assert.equal(second.prediction.retrievedLessonIds.length,1);
 assert.equal(second.prediction.lessonAssessments.length,1);
 assert.equal(second.prediction.lessonAssessments[0].relevance,"APPLIES");
 assert.equal(second.prediction.lessonAssessments[0].effect,"REDUCED_CONFIDENCE");
 assert.match(forecastPrompts.at(-1),/短周期回落不能单独推翻高周期趋势/);
 current+=600100;
 assert.equal(await brain.settleExpired(),1);
 const final=brain.status().stats.failureLearning.lessons[0];
 assert.equal(final.settledAfterUse,1);
 assert.equal(final.correctAfterUse,1);
 assert.equal(final.accuracyAfterUse,100);
 assert.equal(final.repeatFailureCount,0);
});


test("settlement polling reviews already-settled failures even when no forecast is waiting for settlement",async t=>{
 const now=1_800_000_000_000;
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),"event10-ai-drain-failures-"));
 t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
 const prediction={kind:"PREDICTION",id:"queued-failure-1",createdAt:now-1_200_000,
  expiresAt:now-600_000,direction:"DOWN",confidence:.71,regime:"BEAR_TREND",
  reason:"短线跌势仍在延续，因此判断未来十分钟继续下跌。",
  decisiveEvidence:"五分钟和十五分钟均线仍然向下，卖方动能保持。",
  risk:"反弹可能形成快速反转。",
  invalidation:"价格重新站回关键均线并连续收稳。",
  featureVector:{trendScore:-.4,oneMinuteBps:-5,threeMinuteBps:-12,fiveMinuteBps:-20,
   upFrames:0,downFrames:5,bullVotes:0,bearVotes:3}};
 const outcome={kind:"OUTCOME",predictionId:prediction.id,observedAt:now-599_000,
  recordedAt:now-598_900,actual:"UP",correct:false,changePct:.12,
  source:"BINANCE_BTCUSDT_PUBLIC_INDEX_PROXY",officialEventContractResult:false};
 const failedAttempt={kind:"FAILURE_LESSON_ATTEMPT",predictionId:prediction.id,
  attemptedAt:now-1000,nextRetryAt:now+600000,error:"AI_FAILURE_REVIEW_FIELD_INVALID_nextTimeChecklist"};
 const file=path.join(dir,"memory.ndjson");
 fs.writeFileSync(file,[prediction,outcome,failedAttempt].map(x=>JSON.stringify(x)).join("\n")+"\n");
 let reflectionCalls=0;
 const reflection={errorType:"COUNTERTREND_REVERSAL_MISREAD",
  marketContext:"空头背景中出现短线反弹并形成向上反转。",
  rootCause:"过度依赖高周期下跌背景，忽视短周期反转已经获得价格确认。",
  correctiveLesson:"空头背景不代表只能做空；出现短周期价格反转时必须重新比较多空证据。",
  applicabilityTags:["BEAR_TREND","COUNTERTREND"],confidence:.79};
 const fetcher=async(url,options)=>{
  assert.ok(url.includes("api.deepseek.com"));
  reflectionCalls++;
  return new Response(JSON.stringify({choices:[{finish_reason:"stop",
    message:{content:JSON.stringify(reflection)}}]}),{status:200});
 };
 const brain=createEvent10AIBrain({env:{DEEPSEEK_API_KEY:"test-key",
  DEEPSEEK_MODEL:"deepseek-v4-pro",EVENT10_AI_JOURNAL_FILE:file},clock:()=>now,fetcher});
 assert.equal(await brain.settleExpired(),0);
 assert.equal(reflectionCalls,1);
 const state=brain.status();
 assert.equal(state.stats.failureLearning.lessonsStored,1);
 assert.equal(state.stats.failureLearning.failedPredictionsPendingReview,0);
 assert.equal(state.stats.failureLearning.lessons[0].errorType,"COUNTERTREND_REVERSAL_MISREAD");
 assert.deepEqual(state.stats.failureLearning.lessons[0].fallbackFields,["missedEvidence","nextTimeChecklist"]);
 assert.match(state.stats.failureLearning.lessons[0].missedEvidence,/AI未明确指出/);
 assert.match(state.stats.failureLearning.lessons[0].nextTimeChecklist,/空头背景不代表只能做空/);
});


test("context timeframes are evaluated separately and short-term votes cannot redefine the market regime",async t=>{
 const x=fixture(t),brain=createEvent10AIBrain(x);
 const snapshot={ruleEvidence:{trendScore:.2,
  spotPriceAction:{oneMinuteBps:5,threeMinuteBps:8,fiveMinuteBps:12},
  timeframes:{"1m":{available:true,trend:"UP"},"2m":{available:true,trend:"UP"},
   "5m":{available:true,trend:"UP"},"10m":{available:true,trend:"DOWN"},
   "15m":{available:true,trend:"DOWN"},"30m":{available:true,trend:"DOWN"}},
  emaEntry:{"1m":{ema9AccelerationBps:-1},"2m":{ema9SlopeBps:-.5}},
  microstructure:{votes:{aggressiveFlow:"UP",orderBook:"UP",indexKlines:"DOWN"}},
  entryHorizons:{ranges:{"60m":{position:.2},"24h":{position:.4}}}}};
 const result=await brain.predict({snapshot,price:90000,observedAt:x.clock(),ruleDirection:null});
 const v=result.prediction.featureVector;
 assert.equal(result.prediction.regime,"BEAR_TREND");
 assert.equal(v.fastUpFrames,3);
 assert.equal(v.contextDownFrames,3);
 assert.equal(v.fastVsContextConflict,1);
 assert.equal(v.bullMomentumFadeCandidate,1);
 assert.equal(v.momentumDivergenceBps,-7);
});

test("context regime remains backward-compatible while prompt receives calibration buckets and evidence hierarchy",async t=>{
 const x=fixture(t),brain=createEvent10AIBrain(x);
 const snapshot={ruleEvidence:{trendScore:.1,spotPriceAction:{oneMinuteBps:1,threeMinuteBps:2,fiveMinuteBps:3},
  timeframes:{"1m":{available:true,trend:"UP"},"2m":{available:true,trend:"UP"},
   "5m":{available:true,trend:"UP"},"15m":{available:true,trend:"UP"},"30m":{available:true,trend:"UP"}}}};
 const result=await brain.predict({snapshot,price:90000,observedAt:x.clock(),ruleDirection:null});
 assert.equal(result.prediction.regime,"BULL_TREND");
 const journal=fs.readFileSync(x.env.EVENT10_AI_JOURNAL_FILE,"utf8");
 assert.match(journal,/EVENT10_AI_BRAIN_V4_CONTEXT_AND_CALIBRATION/);
});

test("model WAIT response is rejected and converted to a transparent forced direction",async t=>{
 const x=fixture(t,{fetcher:async()=>new Response(JSON.stringify({choices:[{finish_reason:"stop",
  message:{content:JSON.stringify({...answer,direction:"WAIT"})}}]}),{status:200})});
 const brain=createEvent10AIBrain(x);
 const r=await brain.predict({snapshot:{ruleEvidence:{trendScore:-.4,
  spotPriceAction:{oneMinuteBps:-3,threeMinuteBps:-7,fiveMinuteBps:-10}}},price:90000,observedAt:x.clock(),ruleDirection:null});
 assert.ok(["UP","DOWN"].includes(r.prediction.direction));
 assert.equal(r.prediction.status,"FORCED_DIRECTION_AI_ERROR");
 assert.equal(r.prediction.forcedDirection,true);
});
