"use strict";
(() => {
  const kinds={topic:"热门话题",video:"热门视频",creator:"热门创作者"};
  const number=n=>n==null?"—":Number(n).toLocaleString("zh-CN");
  const clock=stamp=>new Date(stamp*1000).toLocaleTimeString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false});
  const site=byId("tk-site"), batch=byId("tk-batch"), grid=byId("tk-items"), modal=byId("tk-modal");
  let kind="video", date="", stamp="", request, signature="", shownDay="";
  const base="https://www.tiktok.com/";
  const videoURL=(row,creator)=>base+"@"+encodeURIComponent(creator||row.UniqueId||row.Author?.UniqueId||"")+
    "/video/"+encodeURIComponent(row.ItemId);
  const title=(row,type)=>type==="topic" ? "#"+(row.Title||"").replace(/^#/,""):
    type==="creator" ? row.NickName||row.UniqueId : row.ItemName||"无标题视频";
  const stats=(r,type)=>type==="topic"?number(r.Play)+" 播放":
    type==="creator"?number(r.FollowerCount)+" 粉丝":number(r.PlayCount)+" 播放 · "+number(r.LikeCount)+" 赞";

  function picture(r,type) {
    const from=type==="creator"&&r.ProfileVideoList?.length?r.ProfileVideoList[0]:r;
    const frame=element("span","tk-picture",type==="topic"?"#":type==="video"?"▶":"@");
    const urls=[...new Set([...(from?.CoverOrigin||[]),...(from?.CoverCropped||[])])]
      .filter(u=>/^https:\/\/[\w.-]+\.tiktokcdn(?:-eu|-us)?\.com\//i.test(u));
    if(urls.length) {
      const img=element("img");
      Object.assign(img,{alt:"",loading:"lazy",decoding:"async",referrerPolicy:"no-referrer"});
      img.onerror=()=>{ if(urls.length) img.src=urls.shift(); else img.remove(); };
      img.src=urls.shift();
      frame.append(img);
    }
    return frame;
  }

  async function open(row,type,details) {
    label("tk-name",title(row,type));
    const box=byId("tk-content"), copy=element("div","tk-description");
    const link=type==="topic"?base+"search?q="+encodeURIComponent(row.Title):
      type==="creator"?base+"@"+encodeURIComponent(row.UniqueId):videoURL(row);
    copy.append(element("strong","",stats(row,type)),element("p","",row.Desc||row.BioDescription||
      (row.UniqueId?"@"+row.UniqueId:"")),patternLink(link,"打开 TikTok ↗"));
    const lead=element("div","tk-lead");
    lead.append(picture(row,type),copy);
    box.replaceChildren(lead);
    const points=row.ScoreSeries||[];
    if(points.length) {
      const timeline=element("div","tk-scores");
      const max=Math.max(1,...points.map(p=>Number(p.Value)));
      for(const point of points) {
        const tick=element("div"), bar=element("progress");
        bar.max=max; bar.value=Number(point.Value);
        const at=new Date(Number(point.Timestamp)*1000);
        tick.append(element("span","",at.toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"})),
          bar,element("span","",number(point.Value)));
        timeline.append(tick);
      }
      box.append(element("h4","","话题热度 · 北京时间"),timeline);
    }
    modal.showModal();
    modal.scrollTop=0;
    if(type==="creator") {
      const pending=element("small","feedback","正在加载关联作品…");
      box.append(pending);
      try {
        const response=await api("/api/tiktok-feed?"+details);
        if(!pending.isConnected||!modal.open) return;
        row=response.items[0];
        pending.remove();
      } catch {
        pending.textContent="暂时无法读取关联作品";
        return;
      }
    }
    const videos=row.ProfileVideoList||[];
    if(videos.length) box.append(element("h4","","关联作品 · "+videos.length));
    for(const video of videos) {
      const item=patternLink(videoURL(video,row.UniqueId),"");
      const desc=element("span","",title(video,"video"));
      desc.append(element("small","",stats(video,"video")));
      item.className="tk-work";
      item.append(picture(video,"video"),desc);
      box.append(item);
    }
  }

  function card(row,i,data) {
    const type=data.kind;
    const btn=element("button","tk-entry"), info=element("span","tk-copy");
    btn.type="button";
    const byline=type==="topic"?"话题":row.UniqueId?"@"+row.UniqueId:row.NickName||kinds[type];
    const top=element("span","tk-rank");
    top.append(element("b","",String(i+1).padStart(2,"0")),element("span","",byline+(row.IsVerified?" ✓":"")));
    info.append(top,element("strong","",title(row,type)),element("small","",stats(row,type)));
    btn.append(picture(row,type),info);
    btn.onclick=()=>open(row,type,new URLSearchParams({site:data.site,kind:type,date:data.date,stamp:data.stamp,creator:i}));
    return btn;
  }

  function draw(data) {
    site.replaceChildren(...Object.entries(data.sites).map(([code,name])=>new Option(name,code,false,code===data.site)));
    shownDay=data.date;
    const batches=data.batches[data.date], selected=batches.find(b=>b.stamp===data.stamp);
    batch.replaceChildren(...batches.map(b=>new Option(clock(b.stamp)+" · "+(b.error?"源站无数据":b.count+" 条"),b.stamp,false,b.stamp===data.stamp)));
    batch.disabled=!batches.length;
    byId("tk-types").replaceChildren(...Object.entries(kinds).map(([k,name])=>patternButton(name,kind===k,()=>{
      kind=k; stamp=""; refresh();
    })));
    byId("tk-days").replaceChildren(...data.days.map((day,i)=>{
      const btn=patternButton(i===0?"今天":i===1?"昨天":day.slice(5).replace("-","/"),day===data.date,()=>{
        date=day; stamp="";  refresh();
      });
      btn.disabled=!data.batches[day].length;
      btn.title=day+" · "+data.batches[day].length+" 批";
      return btn;
    }));
    const homeSite=byId("event-market").value;
    const unavailable = !data.sites[homeSite] && data.site==="US"
      ? "当前运营站点暂无全站榜，显示美国榜 · " : "";
    label("tk-status",unavailable+data.sites[data.site]+" · "+data.date+" · "+batches.length+" 批 · 当前 "+data.items.length+" 条，按来源顺序展示");
    const link=byId("tk-original");
    link.hidden=!data.path;
    if(data.path) link.href="https://huggingface.co/datasets/EinzzCookie/TikTok-Trends/blob/main/"+data.path;
    label("tk-sync",data.checked?"每小时检查 · "+new Date(data.checked*1000).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai"})+
      (data.cached<data.total?" · 同步中 "+data.cached+" / "+data.total:""):"等待首次同步");
    grid.replaceChildren(...data.items.map((r,i)=>card(r,i,data)));
    window.dispatchEvent(new CustomEvent('tk-board-drawn',{detail:data}));
    const all=Object.values(data.batches).flat();
    if(data.kind==="topic"&&all.length&&all.every(b=>b.error)) {
      const note=element("div","tk-reason");
      note.append(element("strong","",data.sites[data.site]+"近七日 "+all.length+" 批话题榜均未返回数据"),
        element("span","","源站采集报错。可查看下方补充话题，或切换至本站视频榜。"),
        patternButton("查看热门视频",false,()=>{kind="video";date=stamp="";refresh();}));
      grid.append(note);
    } else if(!data.items.length) grid.append(element("p","feedback",selected?.error?"源站该批未返回"+kinds[data.kind]+"榜单，可切换至其他分类或批次。":
      selected?"该批榜单为空。":"当前日期暂无已同步榜单。"));
  }

  const cache=new Map();
  const key=(s,k,d="",t="")=>[s,k,d,t].join("/");
  function remember(data,latest=false) {
    const {site:s,kind:k,date:d,stamp:t}=data;
    if(latest) cache.set(key(s,k),data);
    cache.set(key(s,k,d,t),data);
    const batches=data.batches[d];
    if(t===(batches.find(b=>b.count)||batches[0])?.stamp) cache.set(key(s,k,d),data);
  }
  let bundleTag = "";
  async function preload() {
    try {
      const headers = bundleTag ? {"If-None-Match":bundleTag} : {};
      const response = await fetch("/api/tiktok-feed/latest", {headers});
      if (response.status === 401) return location.replace("/");
      if (response.status === 304 && cache.size) {
        if (!signature && !modal.open) refresh(true);
        return;
      }
      if (!response.ok) throw new Error("榜单暂不可用");
      const payload = await response.json();
      cache.clear();
      signature="";
      for(const data of payload) remember(data,true);
      bundleTag = cache.size ? response.headers.get("ETag") : "";
      if(!modal.open) refresh(true);
    } catch { refresh(true); }
  }

  function commit(data,bg) {
    const version=JSON.stringify([data.site,data.kind,data.stamp,data.date,data.checked,data.cached]);
    if(!bg||grid.inert||signature!==version) draw(data);
    signature=version;
    grid.inert=false;
  }

  async function refresh(bg=false) {
    request?.abort();
    const ctl=request=new AbortController();
    const code=site.value||"US";
    const hit=cache.get(key(code,kind,date,stamp));
    if(hit && hit.days[0]===new Date(Date.now()+28800000).toISOString().slice(0,10))
      return commit(hit,bg);
    const params=new URLSearchParams({site:code,kind,compact:"1"});
    if(date) params.set("date",date);
    if(stamp) params.set("stamp",stamp);
    if(!bg) {
      label("tk-status","正在读取榜单…");
      grid.replaceChildren();
      grid.inert=true;
      byId('tk-extra').hidden=true;
      byId("tk-original").hidden=true;
    }
    try {
      const data=await api("/api/tiktok-feed?"+params,{signal:ctl.signal});
      if(request!==ctl) return;
      remember(data,!date&&!stamp);
      commit(data,bg);
    } catch(error) {
      if(request!==ctl) return;
      if(error.status===400 && (date||stamp)){ date=stamp="";return refresh(); }
      grid.inert=false;
      label("tk-status","暂时无法更新榜单 · "+error.message);
    }
  }
  site.onchange=()=>{date=stamp="";refresh();};
  batch.onchange=()=>{
    stamp=batch.value;
    date=shownDay;
    refresh();
  };
  function align() {
    const code=byId("event-market").value;
    site.value=Array.from(site.options).some(o=>o.value===code)?code:"US";
    date=stamp="";refresh();
  }
  byId("event-market").addEventListener("change",align);
  site.add(new Option("美国","US"));
  const initial=byId("event-market").value;
  if(initial!=="JP"&&initial!=="US") site.add(new Option(initial,initial));
  site.value=initial==="JP"?"US":initial||"US";
  // Start from the server's warmed bundle. Fall back to one batch on slow links.
  const slow=setTimeout(()=>{if(!signature&&!request) refresh();},500);
  preload().finally(()=>clearTimeout(slow));
  setInterval(()=>{ if(!document.hidden&&state.view==="home"&&!modal.open) preload(); },300000);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden&&state.view==="home") refresh(true);});
})();
