"use strict";

let radarCategories = [];
let radarLoading = false;

function radarAmazon(query, title, asin) {
  const link = element("a", "text-button", title);
  const url = new URL(asin ? "/dp/" + asin : "/s", "https://www.amazon.co.uk");
  if (!asin) url.searchParams.set("k", query);
  link.href = url.href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function renderRadarCategory() {
  const active = radarCategories[byId("radar-category").value];
  const links = (active?.keywords || []).map(word => radarAmazon(word, word));
  byId("radar-categories").replaceChildren(...links);
  if (active && !links.length) label("radar-categories", "此类目暂无公开关键词");
}

async function loadRadar() {
  if (radarLoading) return;
  radarLoading = true;
  try {
    const {feeds} = await api("/api/radar");
    for (const name of ["discovery", "bestsellers", "categories"]) {
      const entry = feeds[name] || {};
      const date = entry.date || "等待首次同步";
      label("radar-" + name + "-date", entry.error ? date + " · " + entry.error : date);
    }
    byId("radar-discovery").replaceChildren(...(feeds.discovery?.items || []).slice(0, 6).map(row => {
      const li = element("li");
      li.append(radarAmazon(row.query, row.name));
      if (row.reason) li.append(element("p", "", row.reason));
      return li;
    }));
    byId("radar-bestsellers").replaceChildren(...(feeds.bestsellers?.items || []).slice(0, 9).map(row => {
      const li = element("li");
      li.append(element("small", "", row.category), radarAmazon("", row.name, row.asin));
      return li;
    }));
    const select = byId("radar-category");
    const selected = radarCategories[select.value]?.category;
    radarCategories = feeds.categories?.items || [];
    select.replaceChildren(...radarCategories.map((row, index) => new Option(row.name || row.category, index)));
    let preferred = radarCategories.findIndex(row => selected ? row.category === selected :
      row.category === "Phone" && row.keywords.length);
    if (preferred < 0) preferred = radarCategories.findIndex(row => row.keywords.length);
    if (preferred >= 0) select.value = preferred;
    select.disabled = !radarCategories.length;
    renderRadarCategory();
  } catch (error) {
    label("radar-discovery-date", error.message);
  } finally {
    radarLoading = false;
  }
}
byId("radar-category").onchange = renderRadarCategory;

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
