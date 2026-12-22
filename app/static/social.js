"use strict";
(() => {
  const extra=byId("tk-extra"), columns=byId("social-columns");
  const site=byId("social-site"), more=byId("social-more");
  const names={US:"美国",GB:"英国",MX:"墨西哥",BR:"巴西",DE:"德国",FR:"法国",CA:"加拿大",
    JP:"日本",AU:"澳大利亚",ES:"西班牙",IT:"意大利",KR:"韩国",PH:"菲律宾",ID:"印度尼西亚"};
  const platforms={x:"X",facebook:"Facebook",instagram:"Instagram",tiktok:"TikTok"};
  const compact=new Intl.NumberFormat("zh-CN",{notation:"compact",maximumFractionDigits:1});
  const stamp=s=>new Date(s*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",
    month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false});
  const cache=new Map();
  let expanded=false, request, current;

  function link(item,index,metric){
    const row=patternLink(item.url,"");
    row.className="social-link";
    row.append(element("small","",String(index+1).padStart(2,"0")),
      element("span","",item.title),element("small","",metric));
    row.title=item.title+" · "+metric;
    return row;
  }

  window.addEventListener("tk-board-drawn",({detail:data})=>{
    extra.hidden=!data.extra?.length;
    extra.replaceChildren();
    if(extra.hidden) return;
    const isVideo=data.kind==="video";
    const head=element("div","tk-switches");
    const grid=element("div","social-extra-list");
    let all=false;
    const toggle=patternButton("",false,()=>{all=!all;render();});
    const render=()=>{
      toggle.textContent=all?"收起":"查看全部 "+data.extra.length+" 条";
      toggle.hidden=data.extra.length<=8;
      toggle.setAttribute("aria-expanded",String(all));
      grid.replaceChildren(...data.extra.slice(0,all?24:8).map((r,i)=>{
        const plays=compact.format(r.plays)+" 播放";
        return link(r,i,isVideo?plays:r.count+" 条 · "+plays);
      }));
    };
    head.append(element("h4","",isVideo?"达人视频补充":"视频话题补充"),toggle);
    const note=isVideo?"热门创作者作品，按累计播放排序":"从热榜视频和达人作品提取，按出现视频数排序";
    extra.append(head,element("p","feedback",data.sites[data.site]+" · "+data.date+
      " 当日最新样本 · "+note+" · 与原始批次分开展示"),grid);
    render();
  });

  function draw(){
    if(!current) return;
    more.textContent=expanded?"收起":"展开全部";
    more.setAttribute("aria-expanded",String(expanded));
    columns.replaceChildren(...Object.entries(platforms).map(([key,title])=>{
      const card=element("article","social-card social-"+key);
      const section=current.groups[key];
      card.append(element("h4","",title));
      if(!section){
        card.append(element("p","feedback","暂无近七日公开数据"));
        return card;
      }
      const chart=section.source==="GetDayTrends";
      const metric=chart?"GetDayTrends · 站点趋势":"公开帖提及 · "+section.sample+" 条样本";
      const stale=Date.now()/1000-section.updated>10800;
      card.append(element("p","feedback",metric),
        ...section.items.slice(0,expanded?20:6).map((r,i)=>link(r,i,
          chart?(r.volume?r.volume+" 帖":"↗"):r.count+" 条")));
      card.append(element("small","social-stamp",(chart?"X":"Google News")+" · "+
        stamp(section.updated)+" 北京时间"+(stale?" · 缓存":"")));
      return card;
    }));
  }

  async function refresh(code){
    site.value=code;
    request?.abort();
    const cached=cache.get(code);
    current=cached?.data;
    if(current) draw();
    else columns.replaceChildren(element("p","feedback","正在读取"+names[code]+"话题…"));
    if(cached && Date.now()-cached.at<300000) return;
    const ctrl=request=new AbortController();
    try {
      const data=await api("/api/social?site="+code,{signal:ctrl.signal});
      if(request!==ctrl || data.site!==site.value) return;
      current=data;
      cache.set(code,{at:Date.now(),data});
      draw();
    } catch {
      if(request===ctrl&&!current) columns.replaceChildren(element("p","feedback","暂时无法读取话题，请稍后重试。"));
    }
  }
  for(const [code,label] of Object.entries(names)) site.add(new Option(label,code));
  more.onclick=()=>{expanded=!expanded;draw();};
  for(const picker of [site,byId("event-market"),byId("tk-site")])
    picker.addEventListener("change",()=>{expanded=false;refresh(picker.value);});
  refresh(byId("event-market").value||"US");
  setInterval(()=>{if(!document.hidden&&state.view==="home") refresh(site.value);},300000);
})();
