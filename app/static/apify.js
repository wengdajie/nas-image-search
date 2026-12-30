"use strict";
const pod = {site:"", date:"", cache:new Map(), pool:new Map()};
const podStatuses = {ok:"同步完成", off:"采集已关闭", unset:"待管理员配置令牌",
  running:"正在采集",starting:"正在启动",pending:"待采集或额度不足",unknown:"请求未确认，今日不重试",
  failed:"采集失败",empty:"本次未返回标签"};
function resetPodRadar() {
  pod.pool.clear();
  selectPod(byId("event-market").value);
}

function podChart(card) {
  if(card.source!=="apify") return element("span","pod-badge",
    {posts:"公开帖",topic:"TikTok 热榜",video:"视频样本"}[card.source]);
  const wrap=element("div","pod-chart");
  const delta=card.delta;
  if (delta===null) return element("span","feedback","7 日数据不足");
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  const line=document.createElementNS(svg.namespaceURI,"polyline");
  svg.setAttribute("viewBox","0 0 98 32");
  line.setAttribute("points",card.curve.map((n,i)=> (1+16*i)+","+(30-.28*n)).join(" "));
  svg.append(line);
  wrap.classList.toggle("positive",delta>0);
  wrap.title="7 日相对热度 "+card.curve.join(" → ")+"；末两日均值减第 3、4 日均值";
  wrap.append(svg,element("span","",(delta>0?"+":"")+delta.toFixed(1)+" 点"));
  return wrap;
}

function podCopy(text,caption) {
  const btn=catalogButton(caption,async ()=>{
    try {
      if(navigator.clipboard) await navigator.clipboard.writeText(text);
      else {
        const field=element("textarea","copy-field");
        field.value=text;
        document.body.append(field);
        try {field.select(); if(!document.execCommand("copy")) throw new Error();}
        finally {field.remove();}
      }
      btn.textContent="已复制";
      setTimeout(()=>{btn.textContent=caption;},1500);
    } catch {window.prompt("复制内容",text);}
  });
  btn.title=text;
  return btn;
}

// Only break ties. Keep the original motif weights, even when a high
// scoring example has already appeared in another card.
function podExamples(card, pool, used, site, date) {
  const ranked=[];
  const start = Math.floor(Date.parse(date+"T00:00:00Z")/86400000)
    + site.charCodeAt(0)*31 + site.charCodeAt(1);
  let i=0;
  for(const row of pool.values()) {
    const score=card.motifs.reduce((sum,tag,j)=>sum+(row.tags?.includes(tag)?card.motifs.length-j:0),0);
    if(row.image && score) ranked.push({row,score,uses:used.get(row.image)||0,order:i++});
  }
  const count=ranked.length;
  if(!count) return [];
  const offset=start%count;
  const order=item=>(item.order+count-offset)%count;
  ranked.sort((a,b)=>b.score-a.score || a.uses-b.uses || order(a)-order(b));
  return ranked.slice(0,2).map(({row,uses})=>{
    used.set(row.image,uses+1);
    return row;
  });
}

function podCard(card, pool, used) {
  const root=element("article","pod-card");
  const head=element("div","pod-head");
  const topic=card.source==="topic";
  head.append(patternLink((topic?"https://www.tiktok.com/search?q=":"https://www.tiktok.com/tag/")+
    encodeURIComponent(card.tag),(topic?"":"#")+card.tag+" ↗"),podChart(card));
  const number=value=>Number.isFinite(value)?value.toLocaleString("zh-CN"):"—";
  const detail=element("div","pod-detail");
  const stats={
    topic:"话题 #"+card.rank+" · "+number(card.views)+" 播放",
    posts:number(card.posts)+" 条公开帖提及",
    video:number(card.posts)+" 个视频 · "+number(card.views)+" 累计播放",
    apify:"行业 #"+(card.rank??"—")+" · "+number(card.posts)+" 帖 · "+number(card.views)+" 浏览"
  };
  detail.append(head,element("div","feedback",stats[card.source]));
  if (card.kind) {
    const group=element("div","pod-pics");
    for (const row of podExamples(card,pool,used,pod.current.site,pod.current.date)) {
      const btn=catalogButton("",()=>openPattern(row,null));
      btn.title="查看图案 · "+row.title;
      const photo=patternPhoto(row);
      photo.querySelector("img").addEventListener("error",()=>{
        btn.remove();
        if(!group.childElementCount) group.remove();
      });
      btn.append(photo);
      group.append(btn);
    }
    if (group.childElementCount) root.append(group);
    const theme=card.motifs.join(" / ");
    const info=element("div","pod-theme");
    info.append(element("strong","",card.ip?card.ip+" · 需核实授权":card.kind+"搭配"),
                patternSearch("pinterest",theme.replaceAll(" / "," ")+" 手机壳 图案",theme+" ↗",pod.site));
    detail.append(info);
    if(card.phrase) {
      detail.append(element("div","pod-phrase",card.phrase));
      const actions=element("div","pod-actions");
      actions.append(element("span","feedback",card.model_source),podCopy(card.phrase,"复制搜索词"),
        podCopy(card.caption,"复制标签"),patternSearch("tiktok",card.phrase,"搜索验证 ↗",pod.site));
      detail.append(actions);
    }
  } else {
    detail.append(element("span","feedback",(card.industries||[]).join(" · ")));
  }
  root.append(detail);
  return root;
}

function podChoices(group) {
  const cards=pod.current?.cards||[];
  if(group==="ideas") return cards.filter(c=>c.kind);
  return cards.filter(c=>c.group===group);
}

function podBrief(market) {
  if(pod.current?.site!==market) return [];
  return podChoices("ideas").slice(0,5).map(c=>[pod.current.date,"#"+c.tag,
    c.motifs.join(" / "),c.phrase].filter(Boolean).join(" · "));
}

function showPodRadar(data) {
  pod.pool=new Map(["hot","motifs","wallpapers","scenes","illustration","fashion","home"].flatMap(k=>data.patterns?.[k]||[]).map(r=>[r.image,r]));
  if(pod.current) drawDaily();
}

function drawDaily() {
  const current=pod.current;
  if(!current) return;
  const picker=byId("pod-sites");
  if(!picker.options.length) {
    for(const [code,name] of Object.entries(current.sites)) picker.add(new Option(name,code));
  }
  picker.value=current.site;
  label("pod-meta",current.sites[current.site]+" · "+current.date+" · 北京时间 · "+current.cards.length+" 个标签");
  byId("pod-days").replaceChildren(...current.days.map((day,i)=>{
    const button=patternButton(i===0?"今天":i===1?"昨天":day.slice(5).replace("-","/"),day===current.date,
      ()=>selectPod(current.site,i?day:""));
    button.disabled=i>0&&!current.available.includes(day);
    button.title=day+(button.disabled?" · 暂无样本":"");
    return button;
  }));
  const groups={ideas:"图案搭配",rising:"上升",watch:"观察",raw:"未匹配"};
  if(!pod.group||!podChoices(pod.group).length) pod.group=podChoices("ideas").length?"ideas":"raw";
  byId("pod-tabs").replaceChildren(...Object.entries(groups).map(([key,title])=>{
    const count=podChoices(key).length;
    const btn=patternButton(title+" "+count,key===pod.group,()=>{
      pod.group=key;pod.all=false;drawDaily();
    });
    btn.disabled=!count;
    return btn;
  }));
  const selected=podChoices(pod.group);
  const note={ideas:"从当日热榜、达人作品和公开帖提取图案方向。",rising:"Apify 七日曲线 · 末两日均值高于第 3、4 日。",
    watch:"Apify 七日曲线持平、回落或数据不足。",raw:"暂无匹配的图案，可在管理设置补充标签映射。"};
  label("pod-note",selected.length?note[pod.group]:current.cards.length?"当前分组暂无选题。":"当天暂无样本，可切换日期。");
  const grid=byId("pod-cards");
  const used = new Map();
  grid.replaceChildren(...selected.slice(0,pod.all?selected.length:2).map(c=>podCard(c,pod.pool,used)));
  updatePatternTopics(current);
  if(!pod.all) grid.scrollTop=0;
  const more=byId("pod-more");
  more.hidden=selected.length<=2;
  more.textContent=pod.all?"收起":"展开全部 "+selected.length+" 项";
  more.onclick=()=>{pod.all=!pod.all;drawDaily();};
}

function selectPod(site,date="") {
  Object.assign(pod,{site,date,group:"",all:false,current:null});
  updatePatternTopics(null);
  byId("pod-cards").replaceChildren();
  byId("pod-tabs").replaceChildren();
  byId("pod-days").replaceChildren();
  byId("pod-sites").value=site;
  byId("pod-more").hidden=true;
  label("pod-meta","正在读取每日选题…");
  label("pod-note","");
  loadDaily();
}

async function loadDaily() {
  pod.request?.abort();
  const ctl=pod.request=new AbortController();
  const today=new Date(Date.now()+28800000).toISOString().slice(0,10);
  if(pod.date && pod.date<new Date(Date.now()+28800000-6*86400000).toISOString().slice(0,10)) {
    pod.date=""; pod.group="";
  }
  if(pod.current && pod.current.days[0]!==today) updatePatternTopics(null);
  const key=pod.site+"/"+(pod.date||today);
  const hit=pod.cache.get(key);
  if(hit&&hit.data.days[0]===today&&Date.now()-hit.at<240000) {
    pod.current=hit.data;drawDaily();return;
  }
  const params=new URLSearchParams({site:pod.site});
  if(pod.date) params.set("date",pod.date);
  try {
    const data=await api("/api/daily-topics?"+params,{signal:ctl.signal});
    if(ctl!==pod.request) return;
    if(pod.cache.size>=24) pod.cache.delete(pod.cache.keys().next().value);
    pod.cache.set(key,{at:Date.now(),data});
    if(pod.current && (pod.current.date!==data.date||!pod.current.cards.length)) {
      pod.group="";pod.all=false;
    }
    pod.current=data;
    drawDaily();
  } catch(error) {
    if(ctl!==pod.request) return;
    if(error.status===400&&pod.date) return selectPod(pod.site);
    label("pod-note","暂时无法更新 · "+error.message);
    if(!pod.current) label("pod-meta","等待重试");
  }
}

byId("pod-sites").onchange=event=>selectPod(event.target.value,pod.date);
document.addEventListener("DOMContentLoaded",()=>selectPod(byId("event-market").value));
setInterval(()=>{if(!document.hidden&&state.view==="home") loadDaily();},300000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden&&state.view==="home") loadDaily();});

async function loadPodSettings() {
  const form=byId("pod-settings");
  form.inert=true;
  const cfg=await api("/api/admin/apify");
  form.elements.enabled.checked=cfg.enabled;
  for(const name of ["styles","devices"]) form.elements.namedItem(name).value=cfg[name];
  form.elements.token.value="";
  label("pod-account",(cfg.configured?"令牌已配置":"未配置令牌")+" · "+cfg.recent.map(
    ([day,site,status])=>cfg.markets[site]+" "+day.slice(5)+" "+podStatuses[status]).join("　"));
  const b=cfg.budget;
  label("pod-budget",b ? (b.limit>5?"超出免费方案范围，已暂停采集。":"")+
    "账期 "+b.cycle.slice(0,10)+" 至 "+b.end.slice(0,10)+" (UTC) · 账户已用 $"+b.used+" / $"+b.limit+
    " · 本项目按上限预留 $"+b.reserved+" / $4.50 · "+new Date(b.updated*1000).toLocaleString("zh-CN")+" 更新":"等待账户用量同步");
  byId("pod-markets").replaceChildren(...Object.entries(cfg.markets).map(([code,name])=>{
    const label=element("label"), input=element("input");
    Object.assign(input,{type:"checkbox",name:"sites",value:code,checked:cfg.sites.includes(code)});
    label.append(input,name);
    return label;
  }));
  form.inert=false;
}
catalogAction(byId("pod-settings"),async data=>{
  const payload=Object.fromEntries(data);
  payload.enabled=data.has("enabled");
  payload.sites=data.getAll("sites");
  await api("/api/admin/apify",{method:"POST",headers:workspaceHeaders(),body:JSON.stringify(payload)});
  await loadPodSettings();
  pod.cache.clear();
  loadDaily();
  homeResponses.clear();
  feedback("catalog-feedback","已保存。后台每 5 分钟检查采集计划。");
  loadOperations();
});
