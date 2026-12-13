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
    (!eventKind.value || event.kind === eventKind.value)) : eventsShown.slice(0,5);
  byId("event-list").replaceChildren(...matching.map(event => {
    const row = element("li", "event-row");
    const copy = element("div", "event-copy");
    const stamp = element("div", "event-stamp");
    copy.append(element("strong", "", (event.emoji || "📅") + " " + event.name),
      element("small", "", [event.local, event.kind, event.regions?.join("、"), event.themes].filter(Boolean).join(" · ")));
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

async function loadOverview() {
  const market = marketSelect.value;
  overviewRequest?.abort();
  const controller = new AbortController();
  overviewRequest = controller;
  try {
    const params = new URLSearchParams({market});
    if (expandedEvents && eventYear.value) params.set("year",eventYear.value);
    const data = await api("/api/events?" + params, {signal:controller.signal});
    if (overviewRequest !== controller) return;
    if (!params.has("year")) {
      dailyOverview = data;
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
    eventKind.replaceChildren(new Option("全部",""), ...[...new Set(data.items.map(event => event.kind))].map(value => new Option(value,value)));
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
  updateBriefButton();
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

function renderCrossborder(data) {
  const all = byId("news-scope").value === "all";
  const rows = all ? data.news_all : data.news;
  const description = rows.length ? (all ? "所有站点 · 过去 24 小时" : "当前站点及跨站通用资讯") :
    !data.news_all.length && data.latest_news ? "最近一条情报 " + dateText(data.latest_news) + "，已超过 24 小时" :
    data.news_updated ? "此范围过去 24 小时暂无资讯" : "等待首次同步跨境情报";
  label("crossborder-status", feedStatus(description, data.news_updated, data.news_retrying));
  byId("crossborder-rows").replaceChildren(...rows.map(row => operationRow(row.title,
    [row.source, dateText(row.time) + (row.published ? " 发布" : " 首次收录"), row.note].filter(Boolean).join(" · "), row.url)));
}
byId("news-scope").onchange = () => { if (operationsData) renderCrossborder(operationsData); };

async function loadOperations() {
  operationsRequest?.abort();
  const controller = new AbortController();
  operationsRequest = controller;
  const market = marketSelect.value;
  try {
    const data = await api("/api/operations?" + new URLSearchParams({market}), {signal:controller.signal});
    if (operationsRequest !== controller) return;
    operationsData = data;
    updateBriefButton();
    renderCrossborder(data);
    const launchRow = row => operationRow(row.title, [row.date, row.kind, row.note].join(" · "), row.url);
    byId("phone-upcoming").replaceChildren(...data.phone_upcoming.map(launchRow));
    if (!data.phone_upcoming.length) byId("phone-upcoming").append(element("li","feedback","暂无已确认的后续日程。"));
    byId("phone-latest").replaceChildren(...data.phone_history.slice(0,1).map(row =>
      launchRow({...row, kind: "最近发布"})));
    byId("phone-history").replaceChildren(...data.phone_history.slice(1).map(launchRow), ...data.phone_news.map(row =>
      operationRow(row.title, [row.source, dateText(row.time), "官方公告"].join(" · "), row.url)));
    byId("pinterest-keywords").replaceChildren(...data.keywords.map(word => onlineLink("pinterest",
      word + (word.toLowerCase().includes(data.regional_query.toLowerCase()) ? "" : " " + data.regional_query), word)));
    const pinSource = data.pin_source === "google" ? "Google Trends" : "Pinterest Trends";
    const trendDescription = data.trends.length || data.pins.length ? "近 7 天类目新闻与公开趋势信号" :
      "暂无匹配的近期信号。可用关注关键词查看该站点的手机壳素材。";
    label("pinterest-status", feedStatus(trendDescription, data.trends_updated, data.trends_retrying));
    byId("pinterest-rows").replaceChildren(...data.pins.map(row => operationRow(row.name,
      [pinSource, row.weekly].filter(Boolean).join(" · "), onlineUrl("pinterest",row.name + " " + data.regional_query))),
    ...data.trends.map(row => operationRow(row.title, [row.source,dateText(row.time)].join(" · "),row.url)));
  } catch (error) {
    if (error.name !== "AbortError") {
      label("crossborder-status",error.message);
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

function resetWebhook(item = null) {
  editingWebhook = item?.id || null;
  webhookForm.reset();
  webhookForm.elements.url.required = !item;
  webhookForm.elements.url.placeholder = item ? "留空保留现有地址" : "";
  webhookForm.elements.secret.placeholder = item ? "留空保留，填写新地址可清除" : "";
  byId("webhook-reset").hidden = !item;
  if (!item) return;
  for (const key of ["name", "platform", "daily", "item_limit"]) webhookForm.elements[key].value = item[key];
  webhookForm.elements.enabled.checked = !!item.enabled;
  for (const checkbox of webhookForm.querySelectorAll('[name="topics"]')) checkbox.checked = item.topics.includes(checkbox.value);
  webhookForm.elements.name.focus();
}
byId("webhook-reset").onclick = () => resetWebhook();

async function loadWebhooks() {
  const {channels, history} = await api("/api/admin/webhooks");
  byId("webhook-list").replaceChildren(...channels.map(item => {
    const li = element("li");
    const path = "/api/admin/webhooks/" + item.id;
    li.append(element("span", "", [item.name, webhookPlatforms[item.platform], item.enabled ? item.daily : "已暂停"].join(" · ")),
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
    enabled:data.has("enabled"), topics:data.getAll("topics"), item_limit:Number(values.item_limit)});
  resetWebhook();
  await loadWebhooks();
  feedback("catalog-feedback", "推送频道已保存。");
});

loadMarket();
