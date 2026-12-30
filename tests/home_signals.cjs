// Exercise the actual classic scripts with only their initial UI bindings stubbed.
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const ctx = vm.createContext({byId:()=>({}), setInterval(){}, catalogAction(){}, document:{addEventListener(){}}});
for(const script of ["patterns","apify"]) {
  vm.runInContext(fs.readFileSync("app/static/"+script+".js","utf8"),ctx);
}
const pool = new Map(["A","B","C","D","E","X"].map(image=>[image,{image,tags:image==="X"?["线条"]:["海浪"]}]));
const pick = (used,day) => Array.from(ctx.podExamples({motifs:["海浪","线条"]},pool,used,"US",day),r=>r.image);
const used=new Map();
const first=pick(used,"2026-12-29");
assert.deepEqual(first,pick(new Map(),"2026-12-29"));
assert.notDeepEqual(first,pick(new Map(),"2026-12-30"));
for(let i=0;i<3;i++) pick(used,"2026-12-29");
assert.equal(used.size,5);
assert.ok(!used.has("X"));
vm.runInContext("patternState.data={market:'US'}; renderPopular=()=>{}",ctx);
vm.runInContext("Date.now=()=>Date.parse('2026-12-28T16:01:00Z')",ctx);
const today={site:"US",date:"2026-12-29",days:["2026-12-29"],
  cards:[{tag:"wave",kind:"风格",style:"sea",motifs:["海浪"]}]};
ctx.updatePatternTopics(today);
assert.equal(vm.runInContext("patternTopics.get('海浪')",ctx),"wave");
for(const other of [{...today,site:"MX"},{...today,date:"2026-12-28"},
                    {...today,date:"2026-12-28",days:["2026-12-28"]},null]) {
  ctx.updatePatternTopics(today);
  ctx.updatePatternTopics(other);
  assert.equal(vm.runInContext("patternTopics.size",ctx),0);
}
console.log("Stable daily rotation, score priority, site and date isolation passed");

async function checkOverview() {
  let now=0;
  let calls=0;
  const dashboard=vm.createContext({
    Option:class {}, byId:()=>({options:[],add(){},addEventListener(){}}),
    document:{addEventListener(){}}, catalogAction(){}, loadMarket(){},
    Date:{now:()=>now},
    readApiResponse:async response=>{
      assert.equal(response.status,200);
      return response.body;
    },
    fetch:async (url,{headers})=>{
      calls++;
      const same=headers["If-None-Match"];
      if(same) assert.equal(same,url);
      return {status:same ? 304 : 200,body:{url},headers:{get:()=>url}};
    }
  });
  vm.runInContext(fs.readFileSync("app/static/radar-admin.js","utf8"),dashboard);
  const controller={signal:{aborted:false}};
  const first=await dashboard.homeData("MX",controller);
  assert.equal(await dashboard.homeData("MX",controller),first);
  assert.equal(calls,1);
  now+=60000;
  assert.equal((await dashboard.homeData("US",controller)).url,"US");
  assert.equal(await dashboard.homeData("MX",controller),first);
  assert.equal(calls,3);
  now+=60000;
  assert.equal(await dashboard.homeData("MX",controller),first);
  assert.equal(calls,4);
  console.log("Conditional overview refresh and site isolation passed");
}
checkOverview().catch(error=>{console.error(error);process.exitCode=1;});
