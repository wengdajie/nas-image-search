"use strict";
const pod = {site:"", group:"rising", all:false, data:null};
const podStatuses = {ok:"同步完成", off:"采集已关闭", unset:"待管理员配置令牌",
  running:"正在采集",starting:"正在启动",pending:"待采集或额度不足",unknown:"请求未确认，今日不重试",
  failed:"采集失败",empty:"本次未返回标签"};
function resetPodRadar() {
  Object.assign(pod,{site:"",group:"rising",all:false,data:null});
  byId("pod-radar").hidden=true;
}

function podChart(card) {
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

function podCard(card, pool) {
  const root=element("article","pod-card");
  const head=element("div","pod-head");
  head.append(patternLink("https://www.tiktok.com/tag/"+encodeURIComponent(card.tag),"#"+card.tag+" ↗"),podChart(card));
  const number=value=>Number.isFinite(value)?value.toLocaleString("zh-CN"):"—";
  const detail=element("div","pod-detail");
  detail.append(head,element("div","feedback","行业 #"+(card.rank??"—")+" · "+number(card.posts)+" 帖 · "+number(card.views)+" 浏览"));
  if (card.kind) {
    const group=element("div","pod-pics");
    for (const url of card.pics) {
      const row=pool.get(url);
      if(!row) continue;
      const btn=catalogButton("",()=>openPattern(row,null));
      btn.title="查看图案 · "+row.title;
      btn.append(patternPhoto(row));
      group.append(btn);
    }
    if (group.childElementCount) root.append(group);
    const theme=card.motifs.join(" / ");
    const info=element("div","pod-theme");
    info.append(element("strong","",card.ip?card.ip+" · 需核实授权":card.kind+"搭配"),
                patternSearch("pinterest",theme.replaceAll(" / "," ")+" 手机壳 图案",theme+" ↗",pod.site));
    detail.append(info);
    if(card.group==="rising") {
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

function showPodRadar(data) {
  if(!data.apify?.length) return resetPodRadar();
  pod.data=data;
  const current=data.apify.find(r=>r.site===(pod.site||data.market))||data.apify[0];
  pod.site=current.site;
  byId("pod-radar").hidden=false;
  const count=current.cards.length;
  const info=[current.sites[pod.site]+"站",current.date, count+" 个标签",podStatuses[current.state],
    current.date&&current.state!=="ok"?"显示上次快照":"", data.market!==pod.site?"独立站点数据":""];
  label("pod-meta",info.filter(Boolean).join(" · "));
  byId("pod-sites").replaceChildren(...data.apify.map(r=>patternButton(r.sites[r.site],r.site===pod.site,()=>{
    Object.assign(pod,{site:r.site,group:"rising",all:false});showPodRadar(data);
  })));
  const groups={rising:"上升选题",watch:"观察",raw:"未匹配"};
  const rows=key=>current.cards.filter(c=>c.group===key);
  byId("pod-tabs").replaceChildren(...Object.entries(groups).map(([key,title])=>
    patternButton(title+" · "+rows(key).length,key===pod.group,()=>{
      pod.group=key;pod.all=false;showPodRadar(data);
    })));
  const selected=rows(pod.group);
  const pool=new Map(["hot","motifs","wallpapers","scenes"].flatMap(k=>data.patterns[k]||[]).map(r=>[r.image,r]));
  label("pod-note",!selected.length ? (count?"该组暂无标签，可切换分组或站点。":"尚无可用数据。") :
    pod.group==="rising"?"末两日平均热度高于第 3、4 日。建议搜索词需在 TikTok Shop 验证。":
    pod.group==="watch"?"热度持平、回落或曲线不足 7 天，暂不推荐上架。":"行业榜原始标签，尚未匹配机型或风格。可在管理设置补充映射。");
  byId("pod-cards").replaceChildren(...selected.slice(0,pod.all?20:4).map(c=>podCard(c,pool)));
  const more=byId("pod-more");
  more.hidden=selected.length<=4;
  more.textContent=pod.all?"收起":"展开全部 "+selected.length+" 项";
  more.onclick=()=>{pod.all=!pod.all;showPodRadar(data);};
}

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
  homeResponses.clear();
  feedback("catalog-feedback","已保存。后台每 5 分钟检查采集计划。");
  loadOperations();
});
