"use strict";

const marketSelect = byId("event-market");
const eventMore = byId("event-more");
let overviewRequest = null;
let eventsShown = [];
let expandedEvents = false;
try {
  const saved = localStorage.getItem("nas-event-market");
  if ([...marketSelect.options].some(option => option.value === saved)) marketSelect.value = saved;
} catch {}

function renderEvents() {
  byId("event-list").replaceChildren(...eventsShown.slice(0, expandedEvents ? 50 : 5).map(event => {
    const row = element("li", "event-row");
    const copy = element("div", "event-copy");
    const stamp = element("div", "event-stamp");
    copy.append(element("strong", "", event.name),
      element("small", "", [event.local, event.themes || event.kind].filter(Boolean).join(" · ")));
    stamp.append(element("strong", "", event.days ? "还有 " + event.days + " 天" : "今天"), element("small", "", event.date));
    row.append(copy, stamp);
    return row;
  }));
  eventMore.hidden = eventsShown.length <= 5;
  eventMore.setAttribute("aria-expanded", String(expandedEvents));
  eventMore.textContent = expandedEvents ? "收起" : "展开全部";
}

async function loadOverview() {
  const market = marketSelect.value;
  overviewRequest?.abort();
  const controller = new AbortController();
  overviewRequest = controller;
  try {
    const data = await api("/api/events?" + new URLSearchParams({market}), {signal:controller.signal});
    if (overviewRequest !== controller) return;
    label("market-date", data.today + " · " + marketSelect.selectedOptions[0].textContent);
    for (const key of ["today", "indexed", "failed"]) {
      label(key === "today" ? "today-added" : "today-" + key, data.gallery[key].toLocaleString("zh-CN"));
    }
    label("today-index-status", data.gallery.running ? "扫描中 · 已检查 " + data.gallery.checked.toLocaleString("zh-CN") + " 项" :
      data.gallery.finished_at ? "上次扫描 " + new Date(data.gallery.finished_at).toLocaleString("zh-CN") : "等待扫描");
    label("event-status", data.updated ? "策划日历与 Nager.Date 公共假日" :
      data.has_holidays ? "策划日历与 Nager.Date 离线快照" : "策划日历 · 公共假日待同步");
    eventsShown = data.items;
    renderEvents();
  } catch (error) {
    if (error.name !== "AbortError") label("event-status", error.message);
  } finally {
    if (overviewRequest === controller) overviewRequest = null;
  }
}
marketSelect.onchange = () => {
  try { localStorage.setItem("nas-event-market", marketSelect.value); } catch {}
  expandedEvents = false;
  eventsShown = [];
  renderEvents();
  label("event-status", "正在读取活动与节日…");
  loadOverview();
};
eventMore.onclick = () => { expandedEvents = !expandedEvents; renderEvents(); };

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
