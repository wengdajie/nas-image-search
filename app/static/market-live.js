"use strict";
(() => {
  const cities=[
    ["US","美国","纽约","America/New_York","USD"],["DE","德国","柏林","Europe/Berlin","EUR"],
    ["GB","英国","伦敦","Europe/London","GBP"],["MX","墨西哥","墨西哥城","America/Mexico_City","MXN"],
    ["BR","巴西","圣保罗","America/Sao_Paulo","BRL"],["CA","加拿大","多伦多","America/Toronto","CAD"],
    ["FR","法国","巴黎","Europe/Paris","EUR"],["JP","日本","东京","Asia/Tokyo","JPY"],
    ["AU","澳大利亚","悉尼","Australia/Sydney","AUD"],["ES","西班牙","马德里","Europe/Madrid","EUR"],
    ["IT","意大利","罗马","Europe/Rome","EUR"],["KR","韩国","首尔","Asia/Seoul","KRW"],
    ["ID","印尼","雅加达","Asia/Jakarta","IDR"],["PH","菲律宾","马尼拉","Asia/Manila","PHP"]
  ];
  const more=byId("world-all"), container=byId("world-clocks");
  const regions=cities.map(([code,country,city,timeZone,unit])=>{
    const tile=element("div","world-city");
    const date=element("span","world-date"), clock=element("time"), rate=element("span","world-rate");
    const place=element("div","world-place"),flag=element("b","",code);
    place.append(flag,element("span","",country+" · "+city));
    tile.append(place,clock,date,rate);
    const display=new Intl.DateTimeFormat("zh-CN",{timeZone,hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
    const day=new Intl.DateTimeFormat("zh-CN",{timeZone,month:"long",day:"numeric",weekday:"short"});
    return {tile,code,date,clock,rate,unit,display,day};
  });
  const stamp=t=>new Date(t*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"});
  let expanded=false, shown=[], news={}, announcements=[], dates=[], limit=4, count=0;
  function tick(){
    if(document.hidden||state.view!=="home") return;
    const now=new Date();
    for(const r of shown){
      r.clock.textContent=r.display.format(now);
      const text=r.day.format(now);
      if(r.date.textContent!==text) r.date.textContent=text;
    }
  }
  function arrange(){
    const selected=byId("event-market").value;
    shown=regions.slice();
    if(!expanded){
      shown=regions.slice(0,5);
      if(!shown.some(r=>r.code===selected)) shown[4]=regions.find(r=>r.code===selected)||shown[4];
    }
    for(const r of shown) r.tile.classList.toggle("current",r.code===selected);
    container.replaceChildren(...shown.map(r=>r.tile));
    more.setAttribute("aria-expanded",String(expanded));
    more.textContent=expanded?"收起 ▴":"全部站点 ▾";
    tick();
  }
  function rates(data){
    const fx=data.rates||{};
    const times=Object.values(fx).map(r=>r.time);
    const latest=Math.max(...times);
    label("world-status",times.length?"最近报价 "+stamp(latest)+" 北京时间"+(Date.now()/1000-latest>3600?" · 缓存报价":""):"等待首次报价");
    for(const r of regions){
      const q=fx[r.unit];
      if(!q) { r.rate.textContent=r.unit+" · 暂无报价"; continue; }
      const delta=q.change;
      const arrow=element("b",delta>0?"up":delta<0?"down":"flat",delta>0?"▲":delta<0?"▼":"—");
      const price=q.value.toFixed(q.value<0.01?7:q.value<0.1?6:4);
      const stale=Date.now()/1000-q.time>(q.source==="每日"?172800:3600);
      const source=(q.source==="现汇"?"":" · "+q.source)+(stale?" · 缓存":"");
      r.rate.replaceChildren(arrow," 1 "+r.unit+" = ¥"+price+source);
      r.rate.title=stamp(q.time)+" 北京时间 · "+(q.source==="每日"?"每日参考价":"中行"+q.source+"买卖均价")+
        (delta==null?"":" · 较上次 "+delta+"%");
    }
  }
  more.onclick=()=>{expanded=!expanded;arrange();};
  byId("event-market").addEventListener("change",arrange);
  arrange();
  setInterval(tick,1000);

  const input=byId("launch-search"), type=byId("launch-kind"), next=byId("launch-more");
  const norm=s=>s.normalize("NFKC").toLowerCase().replace(/[\s-]+/g,"");
  function render(){
    const query=norm(input.value);
    const official=announcements.map(r=>({...r,kind:"官方公告"}));
    const rows=[...official,...(news.items||[]),...(query?dates:[])].filter(r=>
      (!type.value||type.value===r.kind)&&norm([r.title,r.source,r.brand,r.note].join(" ")).includes(query));
    const unique=Array.from(new Map(rows.map(r=>[r.url,r])).values()).sort((a,b)=>b.time-a.time);
    const list=byId("launch-live");
    list.replaceChildren(...unique.slice(0,limit).map(r=>operationRow(r.title,
      [r.kind,r.source,r.date?"活动 "+r.date:"报道 "+stamp(r.time)].join(" · "),r.url)));
    if(!unique.length) list.append(element("li","feedback",query||type.value?"未找到匹配资讯，可尝试更短的机型名称。":"等待新品资讯同步。"));
    label("launch-state",unique.length+" 条 · 每 30 分钟同步"+
      (news.updated?" · 最近成功 "+stamp(news.updated)+(news.active?.length?"":" · 使用缓存"):""));
    count=unique.length;
    next.hidden=count<=4;
    next.textContent=limit>=unique.length?"收起":"再看 "+Math.min(6,unique.length-limit)+" 条";
  }
  next.onclick=()=>{limit=limit>=count?4:limit+6;render();};
  input.oninput=type.onchange=()=>{limit=4;render();};
  window.addEventListener("phone-reports",({detail:d})=>{
    if(Date.now()-lastUpdate>=300000) update();
    announcements=d.phone_news;
    dates=[...d.phone_upcoming,...d.phone_history].map(row=>({...row,time:Date.parse(row.date)/1000}));
    render();
  });
  let lastUpdate=0;
  async function update(){
    if(document.hidden||state.view!=="home") return;
    try {
      const packet=await api("/api/market-live");
      lastUpdate=Date.now();
      rates(packet.fx);
      news=packet.launches;
      render();
    } catch {label("world-status","暂时无法同步，请留意报价时间");}
  }
  update();
  setInterval(update,300000);
  document.addEventListener("visibilitychange",()=>{tick();update();});
})();
