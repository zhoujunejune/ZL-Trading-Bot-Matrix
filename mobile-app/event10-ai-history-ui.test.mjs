import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
const html=fs.readFileSync(new URL("./index.html",import.meta.url),"utf8");
const source=fs.readFileSync(new URL("./app.js",import.meta.url),"utf8");

test("EVENT10 mascot remains in normal flow and cannot cover signal analysis",()=>{
 const rule=html.match(/\.hero-mascot\{([^}]+)\}/)?.[1]||"";
 assert.match(rule,/position:\s*static/);
 assert.match(rule,/display:\s*block/);
 assert.doesNotMatch(rule,/position:\s*absolute/);
 assert.ok(html.includes('class="hero-mascot"'));
});

test("unchanged AI history payload never destroys expanded analysis DOM",()=>{
 const start=source.indexOf("function renderStableEventAiHistory(");
 const end=source.indexOf("\nfunction event(e,ledger){",start);
 assert.ok(start>=0&&end>start);
 const render=source.slice(start,end);
 assert.ok(render.indexOf("if(signature===state[signatureField])return;")<render.indexOf("root.replaceChildren();"));
 assert.ok(render.includes('querySelectorAll("details[data-ai-id][open]")'));
 assert.ok(render.includes("details.open=openIds.has(id)"));
 assert.ok(render.includes("requestAnimationFrame(restore)"));
 assert.ok(render.includes("window.scrollTo"));
});

test("EVENT10 AI research is separate from existing perpetual AI research",()=>{
 assert.ok(html.includes('id="panel-event10ai"'));
 assert.ok(html.includes('data-go="event10ai"'));
 assert.ok(html.includes(">事件AI</button>"));
 assert.ok(html.includes('id="panel-ai"'));
 assert.ok(html.includes(">永续AI</button>"));
 assert.ok(source.includes('fetch("/event10/api/ai"'));
 assert.ok(source.includes('fetch("/futures/api/ai-memory"'));
 assert.ok(source.includes('if(page==="event10ai")void refreshEvent10AiPage();'));
 assert.ok(source.includes('if(page==="ai")void refreshAiResearch();'));
});

test("EVENT10 AI panel shows independent statistics, memory and round history",()=>{
 for(const id of ["event10AiAccuracy","event10AiUp","event10AiDown","event10AiRolling",
  "event10AiCalibration","event10AiJournal","event10AiSettledMemory","event10AiMemoryUsed",
  "event10AiLastWrite","event10AiReview","event10AiHistoryList"])
  assert.ok(html.includes('id="'+id+'"'),id);
 for(const key of ["stats.calibration","stats.learningReview","memory.lastPredictionSimilarCases",
  'renderStableEventAiHistory("event10AiHistoryList"'])
  assert.ok(source.includes(key),key);
});

test("futures controls and endpoint paths remain present",()=>{
 for(const id of ["panel-futures","futuresLiveOn","futuresLiveOff","futuresRealWalletCard","futuresMarginSave"])
  assert.ok(html.includes('id="'+id+'"'),id);
 for(const api of ["/futures/status","/futures/api/control","/futures/api/ai-memory"])
  assert.ok(source.includes(api),api);
 assert.ok(source.includes("async function refreshFutures()"));
 assert.ok(source.includes("async function refreshAiResearch()"));
});

test("both EVENT10 and perpetual AI deep links are accepted on startup",()=>{
 assert.ok(source.includes('navigate(["event10","event10ai","futures","ai","stats","records","more"].includes(initial)?initial:"event10")'));
});
