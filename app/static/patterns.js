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

function openPattern(row, event) {
  const data = patternState.data;
  label("pattern-caption", event ? event.name + " · " + event.date : row.tags.join(" · ") || "图案参考");
  byId("pattern-photo").replaceChildren(patternPhoto(row, true));
  label("pattern-original", row.title);
  label("pattern-credit", [row.publisher!==row.source && row.publisher,row.source,row.favorites!=null ? "累计 "+row.favorites+" 收藏" : "",
    row.mentions ? "近 30 天样本中「"+row.tags[0]+"」出现 "+row.mentions+" 次，来自 "+row.publishers+" 个来源" : "",
    event ? event.themes : row.time ? "发布于 " + patternDate(row.time) :
    "畅销系列 · " + patternDate(row.updated) + " 采集"].filter(Boolean).join(" · "));
  const refs = [patternLink(row.url,"查看图片出处 ↗")];
  if(row.localTopic) refs.push(patternSearch("tiktok","#"+row.localTopic,"本站选题 · #"+row.localTopic+" ↗",data.market));
  if (row.evidence) refs.push(patternLink(row.evidence.url,row.evidence.label + " · 相关话题 ↗"));
  byId("pattern-links").replaceChildren(...refs);
  const query = [event?.local || event?.name, row.kind==="wallpapers" ? "phone wallpaper" : "", row.source === "Pinterest" ?
    row.tags.join(" ") || row.title.slice(0,45) : row.title, data.regional_query].filter(Boolean).join(" ");
  byId("pattern-more").replaceChildren(...Object.entries({pinterest:"Pinterest",google:"Google 图片",
    amazon:"Amazon",tiktok:"TikTok"}).map(([k,v]) => patternSearch(k, query, v + " ↗", data.market)));
  patternViewer.showModal();
}
patternViewer.onclose = () => byId("pattern-photo").replaceChildren();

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
  if(row.localTopic) card.append(element("small","", "本站灵感 · #"+row.localTopic));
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
  const {hot, motifs=[], wallpapers=[],scenes=[]} = data.patterns;
  const channels = {hot,motifs,wallpapers,scenes};
  const mixed = [];
  for (let i=0; i<Math.max(hot.length,motifs.length,wallpapers.length,scenes.length); i++) {
    for (const list of [motifs,scenes,wallpapers,hot]) if (list[i]) mixed.push(list[i]);
  }
  if(!source && patternTopics.size) {
    for(let i=0;i<mixed.length;i++) {
      const signal=mixed[i].tags.find(tag=>patternTopics.has(tag));
      if(signal) mixed[i]={...mixed[i],localTopic:patternTopics.get(signal)};
    }
    mixed.sort((a,b)=>Number(!!b.focused)-Number(!!a.focused) || Number(!!b.localTopic)-Number(!!a.localTopic));
  }
  const selected = !source ? mixed : channels[source] || hot.filter(item=>item.source===source);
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
    scenes:"近 30 天视觉风格 · 场景与构图",wallpapers:"近 30 天手机壁纸",Pinterest:"Pinterest · 近 30 天发布"})[source] || source + " · 畅销系列";
  label("pinterest-status", !items.length ? "暂无公开图片，稍后会自动重试。" :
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
  label("pattern-themes",[event.themes||event.local,"TikTok 拍摄建议 · "+(cues[event.collection]||"布景开场 → 纹样特写 → 上手展示")].join("  /  "));
  if(seasonOffset>=picks.length) seasonOffset=0;
  byId("pattern-holiday").replaceChildren(...picks.slice(seasonOffset,seasonOffset+6).map(row=>patternCard(row,event)));
  const nextGroup=byId("season-next");
  nextGroup.hidden=picks.length<=6;
  nextGroup.onclick=()=>{seasonOffset+=6;renderSeason();};
}
byId("pattern-event").onchange = e => { patternState.event = e.target.value; renderSeason(); };

function renderPatternBoard(data) {
  const version = JSON.stringify([data.market, data.today, data.patterns]);
  if (version === patternState.signature) return;
  patternState.signature = version;
  patternState.data = data;
  const sources = [["","综合"],["motifs","热门元素"],["wallpapers","手机壁纸"],["scenes","场景与构图"],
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
  renderPopular();
  renderSeason();
}
