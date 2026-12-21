"use strict";

const marketSelect = byId("event-market");
const eventMore = byId("event-more");
const eventYear = byId("event-year");
const eventMonth = byId("event-month");
const eventKind = byId("event-kind");
let overviewRequest = null;
let operationsRequest = null;
let operationsData = null;
let dailyOverview = null;
let newsPage = 0;
const briefButton = byId("export-brief");

function updateBriefButton() {
  briefButton.disabled = !dailyOverview || !operationsData ||
    dailyOverview.market !== marketSelect.value || operationsData.market !== marketSelect.value ||
    dailyOverview.today !== operationsData.today;
}

briefButton.onclick = () => {
  if (briefButton.disabled) return;
  const {today, gallery, items, market} = dailyOverview;
  const data = operationsData;
  const lines = ["# " + marketSelect.selectedOptions[0].textContent + " · 手机壳运营简报 · " + today,
    "", "今日入库 " + gallery.today + " 张（北京时间），已入库 " + gallery.indexed + " 张，扫描失败 " + gallery.failed + " 张。"];
  function section(title, rows) {
    const safeRows = rows.map(row => "- " + row.replace(/[\r\n]+/g, " ").replace(/[\\\[\]<>!*_`]/g, "\\$&"));
    lines.push("", "## " + title, "", ...(safeRows.length ? safeRows : ["暂无符合条件的条目"]));
  }
  const story = row => [row.title, row.source, dateText(row.time), row.url].filter(Boolean).join(" · ");
  section("TikTok Shop · 近 7 天", data.shop.map(row => (row.fresh ? "24h · " : "") + story(row)));
  section("官方解读", [data.shop_guide.title + " " + data.shop_guide.url]);
  section("手机壳短视频脚本", [byId("shoot-text").value, byId("shoot-search").href]);
  section("未来 30 天活动与节日", items.filter(item => item.days >= 0 && item.days <= 30)
    .map(item => [item.date, item.name, item.local, item.themes].filter(Boolean).join(" · ")));
  section("手机发布与展会", data.phone_upcoming.map(item => [item.date, item.title, item.note, item.url].join(" · ")));
  section("24 小时跨境情报", data.news.map(story));
  section("手机壳类目动态", data.trends.map(story));
  section("趋势关键词", data.pins.map(item => [item.name, item.weekly].filter(Boolean).join(" · ")));
  section("关注关键词", data.keywords);
  const link = document.createElement("a");
  link.download = "手机壳运营简报-" + market + "-" + today + ".md";
  link.href = URL.createObjectURL(new Blob([lines.join("\n")], {type:"text/markdown;charset=utf-8"}));
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};
let eventsShown = [];
let expandedEvents = false;
for (let month = 1; month <= 12; month++) eventMonth.add(new Option(month + " 月", String(month).padStart(2,"0")));
try {
  const saved = localStorage.getItem("nas-event-market");
  if ([...marketSelect.options].some(option => option.value === saved)) marketSelect.value = saved;
} catch {}

function renderEvents() {
  const matching = expandedEvents ? eventsShown.filter(event =>
    (!eventMonth.value || event.date.slice(5,7) === eventMonth.value) &&
    (!eventKind.value || event.kind === eventKind.value || event.holiday === eventKind.value)) : eventsShown.slice(0,7);
  byId("event-list").classList.toggle("annual", expandedEvents);
  byId("event-list").replaceChildren(...matching.map(event => {
    const row = element("li", "event-row");
    const copy = element("div", "event-copy");
    const stamp = element("div", "event-stamp");
    copy.append(element("strong", "", (event.emoji || "📅") + " " + event.name),
      element("small", "", [event.local, event.holiday || event.kind, event.regions?.join("、"), event.themes].filter(Boolean).join(" · ")));
    stamp.append(element("strong", "", event.days < 0 ? "已过" : event.days ? "还有 " + event.days + " 天" : "今天"),
      element("small", "", event.date));
    row.append(copy, stamp);
    return row;
  }));
  if (!matching.length) byId("event-list").append(element("li", "feedback", "此时间段没有符合条件的活动。"));
  eventMore.setAttribute("aria-expanded", String(expandedEvents));
  eventMore.textContent = expandedEvents ? "返回近期" : "查看全年";
  byId("event-filters").hidden = !expandedEvents;
}

// Switching back to a market within a minute should not compete with the scanner.
const homeResponses=new Map();
async function homeData(url,controller) {
  const last=homeResponses.get(url);
  if(last&&Date.now()-last.at<55000) return last.data;
  const data=await api(url,{signal:controller.signal});
  if(!controller.signal.aborted) {
    if(homeResponses.size>=24) homeResponses.delete(homeResponses.keys().next().value);
    homeResponses.set(url,{at:Date.now(),data});
  }
  return data;
}

async function loadOverview() {
  const market = marketSelect.value;
  overviewRequest?.abort();
  const controller = new AbortController();
  overviewRequest = controller;
  try {
    const params = new URLSearchParams({market});
    if (expandedEvents && eventYear.value) params.set("year",eventYear.value);
    const data = await homeData("/api/events?" + params,controller);
    if (overviewRequest !== controller) return;
    if (!params.has("year")) {
      dailyOverview = data;
      renderShoot();
      updateBriefButton();
    }
    label("market-date", data.today + " · " + marketSelect.selectedOptions[0].textContent);
    for (const key of ["today", "indexed", "failed"]) {
      label(key === "today" ? "today-added" : "today-" + key, data.gallery[key].toLocaleString("zh-CN"));
    }
    label("today-index-status", data.gallery.running ? "扫描中 · 已检查 " + data.gallery.checked.toLocaleString("zh-CN") + " 项" :
      data.gallery.finished_at ? "上次扫描 " + new Date(data.gallery.finished_at).toLocaleString("zh-CN") : "等待扫描");
    label("event-status", data.updated ? "策划日历与 Nager.Date 公共假日" :
      data.has_holidays ? "策划日历与 Nager.Date 离线快照" : "策划日历 · 公共假日待同步");
    const selectedYear = eventYear.value;
    eventYear.replaceChildren(...data.years.map(year => new Option(year + " 年", year)));
    eventMore.disabled = false;
    if (data.years.includes(Number(selectedYear))) eventYear.value = selectedYear;
    const kind = eventKind.value;
    const kinds = data.items.flatMap(event => [event.kind, event.holiday]).filter(Boolean);
    eventKind.replaceChildren(new Option("全部",""), ...[...new Set(kinds)].map(value => new Option(value,value)));
    if ([...eventKind.options].some(option => option.value === kind)) eventKind.value = kind;
    eventsShown = data.items;
    renderEvents();
  } catch (error) {
    if (error.name !== "AbortError") label("event-status", error.message);
  } finally {
    if (overviewRequest === controller) overviewRequest = null;
  }
}
marketSelect.onchange = () => {
  dailyOverview = null;
  operationsData = null;
  shootIndex = 0;
  newsPage = 0;
  byId("shop-pages").hidden = true;
  byId("shoot-text").hidden = true;
  renderShoot();
  byId("shop-guide").removeAttribute("href");
  label("shop-guide", "读取官方资料…");
  updateBriefButton();
  resetPatternBoard();
  resetPodRadar();
  for (const id of ["crossborder-rows", "phone-upcoming", "phone-latest", "phone-history",
                    "pinterest-keywords", "pinterest-rows"]) byId(id).replaceChildren();
  label("crossborder-status", "正在加载站点情报…");
  label("pinterest-status", "正在加载类目趋势…");
  try { localStorage.setItem("nas-event-market", marketSelect.value); } catch {}
  expandedEvents = false;
  eventMonth.value = "";
  eventsShown = [];
  renderEvents();
  label("event-status", "正在读取活动与节日…");
  loadMarket();
};
eventMore.onclick = () => { expandedEvents = !expandedEvents; loadOverview(); };
eventYear.onchange = loadOverview;
eventMonth.onchange = eventKind.onchange = renderEvents;

function operationRow(title, details, url) {
  const row = element("li");
  const name = url ? element("a", "ops-item-title", title) : element("strong", "", title);
  if (url) {
    name.href = url;
    name.target = "_blank";
    name.rel = "noopener noreferrer";
  }
  row.append(name);
  if (details) row.append(element("small", "", details));
  return row;
}

const operationsDates = new Intl.DateTimeFormat("zh-CN", {month:"numeric", day:"numeric", hour:"2-digit", minute:"2-digit"});
function dateText(stamp) {
  return operationsDates.format(stamp * 1000);
}

function feedStatus(description, updated, retrying) {
  return [description, updated ? "最近同步 " + dateText(updated) : "", retrying ? "等待重试" : ""]
    .filter(Boolean).join(" · ");
}

const localHooks = {
  MX: "¿Cuál elegirías?", BR: "Qual você escolheria?", DE: "Welche Hülle passt zu dir?",
  FR: "Tu préfères laquelle ?", JP: "どっちのケースが好き？"
};
let shootIndex = 0;
function renderShoot() {
  const market = marketSelect.value;
  const events = (dailyOverview?.items || []).filter(item => item.themes && item.days <= 45).slice(0, 4);
  const themes = [...events, {name:"透明壳叠色", themes:"原机色、透明印花", local:"clear"},
    {name:"磁吸支架", themes:"支架开合、横竖屏切换", local:"MagSafe"}];
  const shot = themes[shootIndex % themes.length];
  const hook = localHooks[market] || "Which case would you pick?";
  const query = [operationsData?.regional_query || "phone case", shot.local].join(" ");
  const title = shot.name + " · " + shot.themes;
  const script = shot.local === "MagSafe" ? "先拍支架一秒展开，再横竖切换展示追剧和视频通话，最后并排展示两款配色。" :
    shot.local === "clear" ? "用同一款透明印花壳套上两台不同颜色的手机。贴近镜头展示叠色，再左右分屏让观众投票。" :
    "前 3 秒用「" + shot.themes.split("、")[0] + "」做遮镜转场，切到手机壳同款印花。最后并排展示两种配色，让观众选 A 或 B。";
  label("shoot-name", title);
  label("shoot-script", script + "  “" + hook + "”");
  byId("shoot-search").href = "https://www.tiktok.com/search?q=" + encodeURIComponent(query);
  byId("shoot-text").value = [title, script, hook, query].join("\n");
}
byId("next-shoot").onclick = () => {
  shootIndex++;
  byId("shoot-text").hidden = true;
  renderShoot();
};
byId("copy-shoot").onclick = async () => {
  const field = byId("shoot-text");
  try {
    if (navigator.clipboard) await navigator.clipboard.writeText(field.value);
    else {
      field.hidden = false;
      field.select();
      if (!document.execCommand("copy")) throw new Error();
    }
    field.hidden = true;
    label("copy-shoot", "已复制 ✓");
  } catch {
    field.hidden = false;
    field.select();
    label("copy-shoot", "请手动复制");
  }
  setTimeout(() => label("copy-shoot", "复制脚本"), 2000);
};
renderShoot();

const marketSignals = {MX:/méxico|mexico|mexican|buen fin/i, BR:/brasil|brazil/i, DE:/deutsch|german/i,
  JP:/日本|japan/i, FR:/france|français/i, GB:/british|britain|\buk\b|united kingdom/i,
  CA:/canada|canadian|québec/i, US:/\bu\.?s\b|united states|american/i};
function shopTopic(title) {
  if (/phone case|magsafe|handyhülle|funda.{0,18}celular|capa.{0,18}celular|coque.{0,18}iphone|スマホケース/i.test(title)) return "手机壳";
  if (/polic(y|ies)|fee[s]?\b|commission|tarifa|regelung|regra|comisión|規約/i.test(title)) return "平台规则";
  if (/livestream|\blive\b|ライブ|直播/i.test(title)) return "直播";
  if (/creator|affiliate|creador|influenc|criador|créateur|クリエイター/i.test(title)) return "达人合作";
  if (/black friday|navidad|buen fin|christmas|holiday|cyber|クリスマス|sale\b/i.test(title)) return "节日营销";
  if (/seller|vend|merchant|händler|boutique|出店/i.test(title)) return "商家运营";
  return "平台动态";
}
let tkFilter="";
function renderCrossborder(data) {
  const channel = byId("news-scope").value;
  const shop = channel === "shop";
  const all = byId("news-scope").value === "all";
  const priority = row => 8 * Number(row.fresh) + 2 * Number(marketSignals[data.market].test(row.title))
    + (shopTopic(row.title) === "手机壳" ? 4 : Number(shopTopic(row.title) !== "平台动态"));
  const extra=data.sources?.[channel];
  const base=extra ? extra.rows : shop ? data.shop.slice().sort((a,b)=>priority(b)-priority(a)||b.time-a.time) : all ? data.news_all : data.news;
  const topics=shop ? [...new Set(base.map(r=>shopTopic(r.title)))] : [];
  if(!topics.includes(tkFilter)) tkFilter="";
  byId("tk-topics").replaceChildren(...(topics.length>1 ? ["",...topics].map(topic=>patternButton(topic||"全部",topic===tkFilter,()=>{
    tkFilter=topic;
    newsPage=0;
    renderCrossborder(data);
  })) : []));
  const rows=tkFilter ? base.filter(r=>shopTopic(r.title)===tkFilter) : base;
  const pages = Math.ceil(rows.length / 4);
  newsPage = Math.max(0, Math.min(newsPage, pages - 1));
  byId("shop-pages").hidden = pages <= 1;
  label("shop-page", (newsPage + 1) + " / " + pages);
  byId("shop-prev").disabled = !newsPage;
  byId("shop-next").disabled = newsPage + 1 >= pages;
  const description = channel==="official" ? "官方发布 · 近 45 天" :
    shop||extra ? "7 天内 "+rows.length+" 条 · 24h 内 "+rows.filter(r=>r.fresh).length+" 条" :
    rows.length ? "近 24h · " + rows.length + " 条" : "近 24h 暂无新消息";
  const latest=Math.max(0,...rows.map(r=>r.time));
  const stamp=latest ? " · 最新 "+dateText(latest) : "";
  label("crossborder-status", feedStatus(description+stamp, extra ? extra.updated : shop ? data.shop_updated : data.news_updated,
    extra ? extra.retrying : shop ? data.shop_retrying : data.news_retrying));
  const list = byId("crossborder-rows");
  const items = [];
  let older = false;
  for (const row of rows.slice(newsPage * 4, newsPage * 4 + 4)) {
    if ((shop || channel==="trade") && !row.fresh && !older) {
      items.push(element("li", "older-news", "此前动态 · 近 7 天"));
      older = true;
    }
    const suffix = " - " + row.source;
    const title = row.title.endsWith(suffix) ? row.title.slice(0, -suffix.length) : row.title;
    const item = operationRow(title, [shop ? shopTopic(title) : "", row.source, dateText(row.time) + (shop || extra || row.published ? " 发布" : " 首次收录"),
      row.note].filter(Boolean).join(" · "), row.url);
    if (row.fresh) item.className = "fresh-news";
    items.push(item);
  }
  if (!items.length) {
    items.push(element("li","feedback",extra ? "暂无有效内容，后台将自动重试。" : shop ? "本站暂未收录近 7 天的消息，可先查看官方解读。" :
      "当前范围暂无更新，可切换到 TikTok Shop 查看近 7 天动态。"));
    if (shop) items.push(operationRow("查看本站 TikTok Shop 公开报道", "Google 新闻 · 近 7 天",
      "https://news.google.com/search?q=%22TikTok%20Shop%22%20when%3A7d&gl=" + data.market));
    else if (data.shop.length) {
      items.push(element("li","older-news","补充阅读 · TikTok Shop 近 7 天"));
      for (const row of data.shop.slice(0,3)) items.push(operationRow(row.title, row.source + " · " + dateText(row.time), row.url));
    }
  }
  list.replaceChildren(...items);
  const guide=data.sources?.official.rows[0]||data.shop_guide;
  label("shop-guide",guide.title+" ↗");
  byId("shop-guide").href=guide.url;
}
byId("shop-prev").onclick = () => { newsPage--; renderCrossborder(operationsData); };
byId("shop-next").onclick = () => { newsPage++; renderCrossborder(operationsData); };
byId("news-scope").onchange = () => {
  newsPage = 0;
  tkFilter="";
  if (operationsData) renderCrossborder(operationsData);
};

function renderKeywords(data) {
  const target = byId("keyword-target").value;
  const words = [...new Set([data.regional_query, ...data.keywords])];
  byId("pinterest-keywords").replaceChildren(...words.map(word => {
    const query = word.toLowerCase().includes(data.regional_query.toLowerCase()) ? word : word + " " + data.regional_query;
    return patternSearch(target, query, word, data.market);
  }));
}
byId("keyword-target").onchange = () => { if (operationsData) renderKeywords(operationsData); };

async function loadOperations() {
  operationsRequest?.abort();
  const controller = new AbortController();
  operationsRequest = controller;
  const market = marketSelect.value;
  try {
    const data = await homeData("/api/operations?" + new URLSearchParams({market}),controller);
    if (operationsRequest !== controller) return;
    operationsData = data;
    renderShoot();
    updateBriefButton();
    renderCrossborder(data);
    const launchRow = row => operationRow(row.title, [row.date, row.kind, row.note].join(" · "), row.url);
    byId("phone-upcoming").replaceChildren(...data.phone_upcoming.map(launchRow));
    if (!data.phone_upcoming.length) byId("phone-upcoming").append(element("li","feedback","暂无已确认的后续日程。"));
    byId("phone-latest").replaceChildren(...data.phone_history.slice(0,1).map(row =>
      launchRow({...row, kind: "最近发布"})));
    byId("phone-history").replaceChildren(...data.phone_history.slice(1).map(launchRow), ...data.phone_news.map(row =>
      operationRow(row.title, [row.source, dateText(row.time), "官方公告"].join(" · "), row.url)));
    window.dispatchEvent(new CustomEvent("phone-reports",{detail:data}));
    renderKeywords(data);
    renderPatternBoard(data);
    showPodRadar(data);
  } catch (error) {
    if (error.name !== "AbortError") {
      label("crossborder-status",error.message);
      if (!operationsData) label("shop-guide","站点资料加载失败，稍后自动重试");
      label("pinterest-status",error.message);
    }
  }
}

byId("trend-settings").onclick = () => {
  byId("catalog-open").click();
  selectSettings("trends");
};

function adminChange(path, method, payload) {
  return api(path, {method, headers:workspaceHeaders(), body:JSON.stringify(payload || {})});
}

function settingsButton(title, handler) {
  const button = element("button", "text-button", title);
  button.type = "button";
  button.onclick = async () => {
    button.disabled = true;
    try { await handler(); }
    catch (error) { feedback("catalog-feedback", error.message, true); }
    finally { button.disabled = false; }
  };
  return button;
}

async function loadMembers() {
  const {admin, items} = await api("/api/admin/users");
  const owner = element("li", "", admin + " · 管理员");
  byId("member-list").replaceChildren(owner, ...items.map(item => {
    const li = element("li");
    li.append(element("span", "", item.username + (item.disabled ? " · 已移除" : " · 成员")));
    if (!item.disabled) li.append(settingsButton("移除", async () => {
      if (!confirm("移除 " + item.username + "？该成员会立即退出。")) return;
      await adminChange("/api/admin/users/" + encodeURIComponent(item.username), "DELETE");
      await loadMembers();
      feedback("catalog-feedback", "成员已移除。");
    }));
    return li;
  }));
}
catalogAction(byId("member-form"), async data => {
  await adminChange("/api/admin/users", "POST", Object.fromEntries(data));
  byId("member-form").reset();
  await loadMembers();
  feedback("catalog-feedback", "成员已添加。");
});

const webhookForm = byId("webhook-form");
const webhookPlatforms = {dingtalk:"钉钉", wecom:"企业微信", feishu:"飞书"};
let editingWebhook = null;
const webhookMarkets=byId("webhook-markets");
for (const market of byId("event-market").options) {
  const label=element("label"), input=element("input");
  input.type="checkbox";
  input.name="markets";
  input.value=market.value;
  input.defaultChecked=true;
  label.append(input,market.text);
  webhookMarkets.append(label);
}
function toggleMarkets(){
  webhookMarkets.hidden=!webhookForm.querySelector('[value="radar"]').checked;
}
webhookForm.onchange=toggleMarkets;

function resetWebhook(item = null) {
  editingWebhook = item?.id || null;
  webhookForm.reset();
  toggleMarkets();
  webhookForm.elements.url.required = !item;
  webhookForm.elements.url.placeholder = item ? "留空保留现有地址" : "";
  webhookForm.elements.secret.placeholder = item ? "留空保留，填写新地址可清除" : "";
  byId("webhook-reset").hidden = !item;
  if (!item) return;
  for (const key of ["name", "platform", "daily", "item_limit"]) webhookForm.elements[key].value = item[key];
  webhookForm.elements.enabled.checked = !!item.enabled;
  for (const checkbox of webhookForm.querySelectorAll('[name="topics"]')) checkbox.checked = item.topics.includes(checkbox.value);
  for (const input of webhookMarkets.querySelectorAll("input")) input.checked=item.markets.includes(input.value);
  toggleMarkets();
  webhookForm.elements.name.focus();
}
byId("webhook-reset").onclick = () => resetWebhook();

async function loadWebhooks() {
  const {channels, history} = await api("/api/admin/webhooks");
  byId("webhook-list").replaceChildren(...channels.map(item => {
    const li = element("li");
    const path = "/api/admin/webhooks/" + item.id;
    li.append(element("span", "", [item.name, webhookPlatforms[item.platform], item.enabled ? item.daily : "已暂停", ...(item.topics.includes("radar") ? [item.markets.join(" / ")] : [])].join(" · ")),
      settingsButton("编辑", () => resetWebhook(item)),
      settingsButton("发送测试", async () => {
        await adminChange(path, "POST");
        await loadWebhooks();
        feedback("catalog-feedback", "测试消息已排队，稍后刷新发送记录。");
      }),
      settingsButton("删除", async () => {
        if (!confirm("删除推送频道「" + item.name + "」？")) return;
        await adminChange(path, "DELETE");
        if (editingWebhook === item.id) resetWebhook();
        await loadWebhooks();
      }));
    return li;
  }));
  const status = {waiting:"待发送", sending:"发送中", sent:"成功", failed:"失败"};
  const format = new Intl.DateTimeFormat("zh-CN", {timeZone:"Asia/Shanghai", dateStyle:"short", timeStyle:"short"});
  byId("webhook-history").replaceChildren(...history.map(row => element("li", "",
    [format.format(row.created * 1000), channels.find(item => item.id === row.channel)?.name,
     row.day ? "定时" : "测试", status[row.state], row.error].filter(Boolean).join(" · "))));
}
byId("webhook-reload").onclick = () => loadWebhooks().catch(error => feedback("catalog-feedback", error.message, true));
catalogAction(webhookForm, async data => {
  const values = Object.fromEntries(data);
  await adminChange("/api/admin/webhooks", "POST", {...values, id:editingWebhook,
    enabled:data.has("enabled"), topics:data.getAll("topics"), markets:data.getAll("markets"), item_limit:Number(values.item_limit)});
  resetWebhook();
  await loadWebhooks();
  feedback("catalog-feedback", "推送频道已保存。");
});

loadMarket();
