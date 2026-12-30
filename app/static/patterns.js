"use strict";
const patternState = {source:"", motif:"", page:0, event:"", data:null, signature:""};
const patternViewer = byId("pattern-viewer");
const patternMarkets = {US:"com",GB:"co.uk",MX:"com.mx",BR:"com.br",JP:"co.jp",DE:"de",CA:"ca",FR:"fr"};
const patternSize = 12;
const patternDate = stamp => new Date(stamp * 1000).toLocaleDateString("zh-CN",{month:"numeric",day:"numeric"});

function patternLink(url, title) {
  const a = element("a", "text-button", title);
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

function patternSearch(target, query, title, market) {
  const text = encodeURIComponent(query);
  const urls = {
    google: onlineUrl("google", query) + "&gl=" + market,
    amazon: "https://www.amazon." + (patternMarkets[market] || "com") + "/s?k=" + text,
    tiktok: "https://www.tiktok.com/search?q=" + text,
    pinterest: onlineUrl("pinterest", query)
  };
  return patternLink(urls[target], title);
}

function resetPatternBoard() {
  pulse.request?.abort();
  Object.assign(pulse,{site:"",data:null,active:null});
  for(const id of ["pulse-site","pulse-status","pulse-tabs","pulse-cards","pulse-selection"]) byId(id).replaceChildren();
  patternTopics.clear();
  Object.assign(patternState, {source:"", motif:"", page:0, event:"", data:null, signature:""});
  byId("motif-filters").replaceChildren();
  if (patternViewer.open) patternViewer.close();
  for (const id of ["pattern-sources","pattern-dates","pattern-holiday","pattern-event","pattern-themes"]) {
    byId(id).replaceChildren();
  }
  byId("hot-nav").hidden = true;
}

function patternButton(text, active, onClick) {
  const button = element("button", "", text);
  button.type = "button";
  button.setAttribute("aria-pressed",String(active));
  button.onclick = onClick;
  return button;
}

function patternPhoto(row, large=false) {
  const frame = element("div", "pattern-image");
  const img = element("img");
  img.alt = row.title;
  img.decoding = "async";
  img.referrerPolicy = "no-referrer";
  img.loading = large ? "eager" : "lazy";
  img.onerror = () => {
    if (large && img.src !== row.image) { img.src = row.image; return; }
    frame.classList.add("unavailable");
    frame.replaceChildren(element("span","", row.source + " 图片暂不可用"));
  };
  img.src = large && row.image.startsWith("https://cdn.shopify.com/") ?
    row.image.replace("width=400","width=800") : row.image;
  frame.append(img);
  return frame;
}

const pulse = {site:"", data:null, filter:"", active:null, request:null, loaded:0};
const pulseRules = {
  "":["全部方向","近 7 天本站话题与视频标签推导，点选方向匹配下方素材"],
  rising:["趋势上升","同一话题在相邻两天的本站榜单中名次提升"],
  steady:["持续热门","近 7 天至少 3 天匹配同一方向，最近一期仍有出现"],
  new:["新兴元素","同源至少有 2 天历史样本，该方向在本周样本中首次出现"]
};

function topicText(card) {
  return (card.source==="topic" ? "" : "#")+card.tag;
}

function drawPulse() {
  const data = pulse.data;
  if (!data) return;
  const picker = byId("pulse-site");
  picker.replaceChildren(...Object.entries(data.sites).map(([code,name]) => new Option(name,code)));
  picker.value = data.site;
  picker.disabled = false;
  const list = key => data.cards.filter(c => !key || c.signals.includes(key));
  byId("pulse-tabs").replaceChildren(...Object.entries(pulseRules).map(([key,[title]]) =>
    patternButton(title+" "+list(key).length, pulse.filter===key, ()=>{
      pulse.filter=key;
      patternState.motif="";
      pulse.active=null;
      patternState.page=0;
      drawPulse();
      renderPopular();
    })));
  const cards=list(pulse.filter);
  const summary = data.date ? data.date+" · 近 7 天有 "+data.coverage+" 天数据" : "本站近 7 天暂无样本";
  label("pulse-status",(data.cached ? "缓存 · " : "")+summary+" · "+pulseRules[pulse.filter][1]+(data.date && !cards.length ? " · 暂无符合条件的方向" : ""));
  const source={topic:"话题榜",video:"热门视频",posts:"视频标签",apify:"Apify"};
  byId("pulse-cards").replaceChildren(...cards.map(card=>{
    const button=patternButton("",pulse.active===card,()=>{
      pulse.active=pulse.active===card ? null : card;
      Object.assign(patternState,{source:"",motif:"",page:0});
      drawPulse();
      renderPopular();
    });
    const rank=card.rank ? " 第 "+card.rank+" 名" : "";
    const status=[card.gain ? "↑ "+card.gain+" 位" : "",card.signals.includes("new") ? "新兴" : "",
      card.days+" 天出现",card.tags+" 个标签"].filter(Boolean).join(" · ");
    button.append(element("strong","",card.motifs.join(" / ")),element("span","",topicText(card)),
      element("small","",source[card.source]+rank),element("small","",status));
    button.title=topicText(card)+" · "+status;
    return button;
  }));
  const selection=byId("pulse-selection");
  selection.replaceChildren();
  if (pulse.active) {
    const tag=topicText(pulse.active);
    selection.append(patternSearch("tiktok",tag,"在 TikTok 查看 "+tag+" ↗",data.site),
      patternButton("取消方向筛选",false,()=>{pulse.active=null;drawPulse();renderPopular();}));
  }
}

async function loadPulse(site) {
  pulse.request?.abort();
  const ctl=pulse.request=new AbortController();
  const filtered=!!pulse.active || !!pulse.filter;
  Object.assign(pulse,{site,filter:"",active:null,data:null,loaded:Date.now()});
  for(const id of ["pulse-tabs","pulse-cards","pulse-selection"]) byId(id).replaceChildren();
  const picker=byId("pulse-site");
  if (picker.options.length) picker.value=site;
  label("pulse-status","正在读取 "+site+" 站点趋势…");
  if(filtered || patternState.data) renderPopular();
  try {
    const data=await api("/api/pattern-directions?site="+encodeURIComponent(site),{signal:ctl.signal});
    if(pulse.request!==ctl || data.site!==site) return;
    pulse.data=data;
    drawPulse();
    renderPopular();
  } catch(error) {
    if(ctl.signal.aborted) return;
    label("pulse-status",error.message);
    byId("pulse-selection").replaceChildren(patternButton("重试",false,()=>loadPulse(site)));
  }
}
byId("pulse-site").onchange=e=>loadPulse(e.target.value);

let patternTransfer;
function pastedReference(event) {
  const file=Array.from(event.clipboardData?.files || []).find(f=>/^image\/(jpeg|png|webp)$/.test(f.type));
  if (!file || !patternViewer.open || !patternTransfer?.view) return;
  event.preventDefault();
  const view=patternTransfer.view;
  patternTransfer.abort();
  patternViewer.close();
  useReference(file,view);
}
patternViewer.onpaste=pastedReference;
// Use only CORS-readable previews. Never send browser cookies or a referrer.
async function browserReference(url, signal) {
  const image=new Image();
  image.crossOrigin="anonymous";
  image.referrerPolicy="no-referrer";
  const cancel=()=>image.removeAttribute("src");
  const timer=setTimeout(cancel,5000);
  signal.addEventListener("abort",cancel,{once:true});
  try {
    image.src=url;
    await image.decode();
    if (signal.aborted || image.naturalWidth*image.naturalHeight>4000000 ||
        Math.max(image.naturalWidth,image.naturalHeight)>8192) return null;
    const canvas=document.createElement("canvas");
    canvas.width=image.naturalWidth;
    canvas.height=image.naturalHeight;
    canvas.getContext("2d").drawImage(image,0,0);
    return await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort",cancel);
  }
}

function referenceActions(row) {
  const actions=byId("pattern-actions");
  const buttons=Object.entries({image:"本地搜图",mockups:"样机合成",ai:"AI 二创"}).map(([view,title]) =>
    patternButton(title,false,async()=>{
      buttons.forEach(button=>button.disabled=true);
      const ctl=patternTransfer=new AbortController();
      ctl.view=view;
      feedback("pattern-action-status","正在读取灵感图… 也可复制预览图后粘贴到此处。");
      try {
        const response=await fetch("/api/pattern-reference",{method:"POST",headers:workspaceHeaders(),
          body:JSON.stringify({image:row.image}),signal:ctl.signal});
        const blob=response.status===502 ? await browserReference(row.image,ctl.signal) :
          response.ok ? await response.blob() : null;
        if(!blob) await readApiResponse(response);
        if(!patternViewer.open || ctl.signal.aborted) return;
        const suffix={"image/png":"png","image/webp":"webp","image/jpeg":"jpg"}[blob.type];
        if(!suffix) throw new Error("来源未返回可用的图片");
        const name=(row.tags[0] || "灵感").replace(/[^a-z0-9\u4e00-\u9fff]/gi,"").slice(0,24);
        const file=new File([blob],name+"-"+Date.now()+"."+suffix,{type:blob.type});
        patternViewer.close();
        await useReference(file,view);
      } catch(error) {
        if(!ctl.signal.aborted) feedback("pattern-action-status",error.message+"。也可右键复制预览图，再按 Ctrl+V 继续"+title+"。",true);
      } finally {
        buttons.forEach(button=>button.disabled=false);
      }
    }));
  actions.replaceChildren(...buttons);
  feedback("pattern-action-status","使用预览图，AI 二创仅带入参考图。");
}

function openPattern(row, event) {
  referenceActions(row);
  const data = patternState.data;
  label("pattern-caption", event ? event.name + " · " + event.date : row.tags.join(" · ") || "图案参考");
  byId("pattern-photo").replaceChildren(patternPhoto(row, true));
  label("pattern-original", row.title);
  label("pattern-credit", [row.publisher!==row.source && row.publisher,row.source,row.favorites!=null ? "累计 "+row.favorites+" 收藏" : "",
    row.mentions ? "近 30 天样本中「"+row.tags[0]+"」出现 "+row.mentions+" 次，来自 "+row.publishers+" 个来源" : "",
    event ? event.themes : row.time ? "发布于 " + patternDate(row.time) :
    "畅销系列 · " + patternDate(row.updated) + " 采集"].filter(Boolean).join(" · "));
  const refs = [patternLink(row.url,"查看图片出处 ↗")];
  if(row.localTopic) refs.push(patternSearch("tiktok",row.localTopic,(row.topicSite||data.market)+" 选题 · "+row.localTopic+" ↗",row.topicSite || data.market));
  if (row.evidence) refs.push(patternLink(row.evidence.url,row.evidence.label + " · 相关话题 ↗"));
  byId("pattern-links").replaceChildren(...refs);
  const query = [event?.local || event?.name, row.kind==="wallpapers" ? "phone wallpaper" : "", row.source === "Pinterest" ?
    row.tags.join(" ") || row.title.slice(0,45) : row.title, data.regional_query].filter(Boolean).join(" ");
  byId("pattern-more").replaceChildren(...Object.entries({pinterest:"Pinterest",google:"Google 图片",
    amazon:"Amazon",tiktok:"TikTok"}).map(([k,v]) => patternSearch(k, query, v + " ↗", data.market)));
  patternViewer.showModal();
}
patternViewer.onclose = () => {
  patternTransfer?.abort();
  patternTransfer=null;
  byId("pattern-photo").replaceChildren();
};

function patternCard(row, event=null) {
  const card = element("button","pattern-card");
  card.type = "button";
  const photo = patternPhoto(row);
  if (row.kind) photo.classList.add(row.kind);
  const tags = row.tags.slice(0,2).join(" · ");
  const title = event || row.source==="Wallhaven" ? row.title : tags || row.title;
  const historic = row.updated && Date.now()/1000 - row.updated > 7*86400;
  const source = (row.publisher || row.source) + (event ? "" : row.time ? " · " + patternDate(row.time) : historic ? " · 历史快照" : " · 畅销系列");
  const badge = event ? (row.kind==="season"?"场景与配色":"商品应用") : row.favorites!=null ? "♥ "+row.favorites+" 收藏" : row.kind==="wallpapers" ? "手机壁纸" : row.kind==="motifs" ?
    (row.publishers>1 ? row.publishers+" 个来源" : "图案元素") :
    row.focused ? "已关注" : row.shared ? "双品牌畅销纹样" : row.evidence ? "话题相关" : "";
  if (badge) photo.append(element("span","pattern-badge",badge));
  card.append(photo,element("strong","",title),element("small","",source));
  if(row.localTopic) card.append(element("small","", (row.topicSite || patternState.data.market)+" 灵感 · "+row.localTopic));
  if (row.palette?.length) {
    const strip = element("span","wall-colors");
    for (const value of row.palette.slice(0,5)) {
      if (!/^#[0-9a-f]{6}$/i.test(value)) continue;
      const swatch = element("i");
      swatch.style.backgroundColor = value;
      swatch.title = value;
      strip.append(swatch);
    }
    card.append(strip);
  }
  card.title = row.title;
  card.onclick = () => openPattern(row,event);
  return card;
}

// The daily picker also supports sites absent from the main dashboard.
// Never promote yesterday's topics or another market's signals.
let patternTopics = new Map();
function updatePatternTopics(current) {
  const signals = new Map();
  const today=new Date(Date.now()+28800000).toISOString().slice(0,10);
  if(current && current.site===patternState.data?.market && current.date===today && current.days[0]===today) {
    for(const card of current.cards) {
      if(!card.kind || !card.style) continue;
      for(const tag of card.motifs) if(!signals.has(tag)) signals.set(tag,card.tag);
    }
  }
  if(signals.size===patternTopics.size && [...signals].every(([k,v])=>patternTopics.get(k)===v)) return;
  patternTopics=signals;
  if(patternState.data && !patternState.source) renderPopular();
}

function renderPopular() {
  const {data,source} = patternState;
  if (!data) return;
  const {hot,motifs=[],wallpapers=[],scenes=[],illustration=[],fashion=[],home=[]} = data.patterns;
  const channels = {hot,motifs,wallpapers,scenes,illustration,fashion,home};
  const mixed = [];
  for (let i=0; i<Math.max(...Object.values(channels).map(list=>list.length)); i++) {
    for (const list of [motifs,scenes,wallpapers,hot,illustration,fashion,home]) if (list[i]) mixed.push(list[i]);
  }
  channels.palette=mixed.filter(r=>r.palette?.length);
  channels.illustration=mixed.filter(r=>r.kind==="illustration" || r.tags.some(t=>/插画|手绘|水彩/.test(t)));
  const signals=new Map();
  if(pulse.data) {
    for(const card of pulse.active ? [pulse.active] : pulse.data.cards.filter(c=>!pulse.filter || c.signals.includes(pulse.filter)))
      for(const tag of card.motifs) if(!signals.has(tag)) signals.set(tag,topicText(card));
  } else if(!pulse.site || pulse.site===data.market) {
    for(const [tag,topic] of patternTopics) signals.set(tag,"#"+topic);
  }
  let selected = !source ? mixed : channels[source] || hot.filter(item=>item.source===source);
  if(signals.size) {
    selected = [...selected];
    const priority=new Map([...signals.keys()].map((tag,i)=>[tag,i]));
    for(let i=0;i<selected.length;i++) {
      const signal=selected[i].tags.filter(tag=>signals.has(tag)).sort((a,b)=>priority.get(a)-priority.get(b))[0];
      if(signal) selected[i]={...selected[i],localTopic:signals.get(signal),topicSite:pulse.site,topicRank:priority.get(signal)};
    }
    selected.sort((a,b)=>Number(!!b.focused)-Number(!!a.focused) || (a.topicRank??signals.size)-(b.topicRank??signals.size));
  }
  if(pulse.active || pulse.filter) selected=selected.filter(r=>r.tags.some(t=>signals.has(t)));
  const counts = new Map();
  for (const item of selected) for (const tag of item.tags) counts.set(tag,(counts.get(tag)||0)+1);
  const popular = [...counts].sort((a,b)=>b[1]-a[1]).slice(0,10);
  if (!popular.some(([tag])=>tag===patternState.motif)) patternState.motif="";
  byId("motif-filters").replaceChildren(...popular.map(([tag,count])=>patternButton(tag+" · "+count,
    patternState.motif===tag,()=> {
      patternState.motif = tag===patternState.motif ? "" : tag;
      patternState.page=0;
      renderPopular();
    })));
  const items = selected.filter(item=>!patternState.motif || item.tags.includes(patternState.motif));
  byId("pinterest-rows").classList.toggle("wallpaper-grid",source==="wallpapers");
  const pages = Math.max(1,Math.ceil(items.length / patternSize));
  patternState.page = Math.min(patternState.page,pages-1);
  const start = patternState.page * patternSize;
  byId("pinterest-rows").replaceChildren(...items.slice(start,start + patternSize).map(row => patternCard(row)));
  byId("hot-nav").hidden = pages < 2;
  byId("hot-prev").disabled = start === 0;
  byId("hot-next").disabled = patternState.page >= pages-1;
  label("hot-count",(patternState.page+1) + " / " + pages);
  const latest = Math.max(0,...items.map(row => row.updated));
  const cached = Date.now()/1000 - latest > 7*86400;
  const origin = ({"":"品牌与近 30 天灵感",hot:"品牌畅销系列",motifs:"近 30 天图案 · 按跨来源出现情况推荐",
    palette:"图片配色",illustration:"插画与手绘",fashion:"服饰设计",home:"家居设计",
    scenes:"近 30 天视觉风格 · 场景与构图",wallpapers:"近 30 天手机壁纸",Pinterest:"Pinterest · 近 30 天发布"})[source] || source + " · 畅销系列";
  label("pinterest-status", !items.length ? (pulse.active || pulse.filter ? "该方向暂无匹配图片，可切换分类或取消方向筛选。" : "暂无公开图片，稍后会自动重试。") :
    origin + " · " + items.length + " 张 · " + patternDate(latest) + (cached ? " 历史快照" : " 采集"));
  for (const button of byId("pattern-sources").children) {
    button.setAttribute("aria-pressed", String(button.value === source));
  }
}
byId("hot-prev").onclick = () => { patternState.page--; renderPopular(); };
byId("hot-next").onclick = () => { patternState.page++; renderPopular(); };

let seasonMode="",seasonOffset=0;
function renderSeason() {
  const data = patternState.data;
  if (!data) return;
  const events = data.patterns.events.filter(event => event.days > 30);
  const key = e => e.date + "-" + e.name;
  const event = events.find(e => key(e) === patternState.event) || events[0];
  const picker = byId("pattern-event");
  picker.replaceChildren(...events.map(e => new Option(e.date + " · " + e.name, key(e))));
  picker.disabled = !event;
  byId("pattern-dates").replaceChildren();
  byId("pattern-holiday").replaceChildren();
  byId("season-options").replaceChildren();
  byId("season-next").hidden=true;
  if (!event) {
    label("pattern-themes","本站未来 31–365 天暂无匹配的节日图案。");
    return;
  }
  if (picker.dataset.last!==key(event)) {seasonMode="";seasonOffset=0;}
  picker.dataset.last=key(event);
  patternState.event = picker.value = key(event);
  const next = events.slice(0,5);
  if (!next.includes(event)) next[next.length-1] = event;
  for (const item of next) {
    const button = patternButton(item.emoji + " " + item.name,item === event,() => {
      patternState.event = key(item);
      renderSeason();
    });
    button.append(element("small","",item.date.slice(5).replace("-","/") + " · 还有 " + item.days + " 天"));
    byId("pattern-dates").append(button);
  }
  const rows=data.patterns.collections[event.collection]||[];
  const types={"":rows,scene:rows.filter(r=>r.kind==="season"),product:rows.filter(r=>r.kind!=="season")};
  if(!types[seasonMode].length) seasonMode="";
  byId("season-options").replaceChildren(...Object.entries({"":"全部灵感",scene:"布景与配色",product:"商品应用"}).filter(([k])=>types[k].length)
    .map(([k,t])=>patternButton(t+" · "+types[k].length,seasonMode===k,()=>{seasonMode=k;seasonOffset=0;renderSeason();})));
  const picks=types[seasonMode];
  const cues={hearts:"礼盒拆封 → 同色穿搭",roses:"花束入镜 → 送礼特写",summer:"旅行清单 → 户外实拍",winter:"灯串前景 → 节日包装",spooky:"暗场转亮 → 道具变装",check:"开学书桌 → 通勤搭配"};
  label("pattern-themes",[event.theme==="palette" ? "暂无专属素材 · 通用配色参考" : event.themes||event.local,"TikTok 拍摄建议 · "+(cues[event.theme || event.collection]||"布景开场 → 纹样特写 → 上手展示")].join("  /  "));
  if(seasonOffset>=picks.length) seasonOffset=0;
  byId("pattern-holiday").replaceChildren(...picks.slice(seasonOffset,seasonOffset+6).map(row=>patternCard(row,event)));
  const nextGroup=byId("season-next");
  nextGroup.hidden=picks.length<=6;
  nextGroup.onclick=()=>{seasonOffset+=6;renderSeason();};
}
byId("pattern-event").onchange = e => { patternState.event = e.target.value; renderSeason(); };

function renderPatternBoard(data) {
  if (patternState.data?.market !== data.market) {
    patternTopics.clear();
    loadPulse(data.market);
  } else if(!pulse.active && !pulse.filter && Date.now()-pulse.loaded>300000) loadPulse(pulse.site);
  const version = JSON.stringify([data.market, data.today, data.patterns]);
  if (version === patternState.signature) return;
  patternState.signature = version;
  patternState.data = data;
  const sources = [["","综合"],["motifs","纹样元素"],["illustration","插画"],["wallpapers","手机壁纸"],
    ["palette","配色"],["fashion","服饰"],["home","家居"],["scenes","场景与构图"],
    ...Array.from(new Set(data.patterns.hot.map(row => row.source)), source=>[source,source])];
  if (!sources.some(([s])=>s===patternState.source)) patternState.source = "";
  byId("pattern-sources").replaceChildren(...sources.map(([source,title]) => {
    const button = patternButton(title, source === patternState.source,() => {
      patternState.source = source;
      patternState.motif = "";
      patternState.page = 0;
      renderPopular();
    });
    button.value = source;
    return button;
  }));
  const failed=data.patterns.failed || [];
  const backup=Object.keys(data.patterns.fallback || {});
  label("pattern-health",[failed.length ? failed.length+" 路未返回新图，保留可用快照" : "",
    backup.length ? backup.length+" 路已启用备选来源或排序" : ""].filter(Boolean).join(" · "));
  byId("pattern-health").title=[...failed,...Object.entries(data.patterns.fallback || {}).map(([key,value])=>key+" → "+value)].join(", ");
  renderPopular();
  renderSeason();
}
