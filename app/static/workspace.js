"use strict";
let workspaceAccount = {};
let marketTicket = 0;

function workspaceHeaders() {
  return {"Content-Type":"application/json", "X-NAS-CSRF":workspaceAccount.csrf || ""};
}

function onlineUrl(source, query) {
  const origin = source === "google" ? "https://www.google.com/search" : "https://www.pinterest.com/search/pins/";
  const url = new URL(origin);
  url.searchParams.set("q", query);
  if (source === "google") url.searchParams.set("tbm", "isch");
  return url.href;
}

function onlineLink(source, query, title, className = "text-button") {
  const link = element("a", className, title);
  link.href = onlineUrl(source, query);
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function showInspirations() {
  const month = new Date().getMonth() + 1;
  const seasonal = month === 12 ? ["圣诞暖红","圣诞红色手机壁纸"] :
    month === 1 || month === 2 ? ["新年氛围","新年红色手机壁纸"] :
    month === 10 ? ["万圣节","Halloween phone wallpaper red dark"] : ["暖红配色","暖红色手机壁纸"];
  const themes = [
    {key:"festive", name:seasonal[0], query:seasonal[1], source:"节日与配色"},
    {key:"ice", name:"冰川蓝", query:"glacier aesthetic phone wallpaper", source:"Pinterest Predicts 2026"},
    {key:"ink", name:"留白与纸艺", query:"minimal origami phone wallpaper", source:"图案灵感"},
    {key:"silk", name:"香槟色与微光", query:"champagne silk phone wallpaper", source:"图案灵感"}
  ];
  byId("inspiration-grid").replaceChildren(...themes.map(theme => {
    const li = element("li", "inspiration-card");
    const link = onlineLink("pinterest", theme.query, "", "inspiration-link");
    const art = element("img");
    art.src = "/static/inspiration-" + theme.key + ".webp";
    art.alt = "";
    art.width = 420;
    art.height = 420;
    art.decoding = "async";
    art.addEventListener("error", () => art.hidden = true, {once:true});
    const caption = element("div", "inspiration-caption");
    caption.append(element("span", "", theme.source), element("strong", "", theme.name));
    link.append(art, caption);
    li.append(link);
    return li;
  }));
}

async function loadMarket() {
  loadRadar();
  const ticket = ++marketTicket;
  try {
    const data = await api("/api/market");
    if (ticket !== marketTicket) return;
    label("trend-title", data.source === "google" && data.items.length ? "Google Trends 主题线索" : "Pinterest 流行趋势");
    const updated = data.updated ? new Date(data.updated * 1000).toLocaleString("zh-CN") + " 更新" : "";
    const annual = [
      {name:"冰川蓝", query:"Cool Blue glacier aesthetic"},
      {name:"诗人风格", query:"Poetcore vintage book aesthetic"},
      {name:"宇宙幻境", query:"Extra Celestial space aesthetic"}
    ];
    const status = !data.enabled ? "自动更新已暂停" :
      data.error ? [data.error, updated].filter(Boolean).join(" ") : updated || "等待首次同步公开趋势";
    label("pinterest-status", data.items.length ? status : status + " · Pinterest Predicts 2026 年度参考");
    byId("pinterest-rows").replaceChildren(...(data.items.length ? data.items : annual).map(row => {
      const li = element("li");
      li.append(onlineLink("pinterest", (row.query || row.name) + " phone wallpaper", row.name),
        element("strong", "rank-value", row.weekly || "年度主题"));
      return li;
    }));
    byId("pinterest-keywords").replaceChildren(...(data.keywords || []).map(word =>
      onlineLink("pinterest", word, word)));
  } catch (error) {
    if (ticket === marketTicket) label("pinterest-status", error.message);
  }
}

async function loadMarketSettings() {
  const form = byId("market-settings");
  form.inert = true;
  try {
    const cfg = await api("/api/admin/market");
    form.elements.hours.value = cfg.hours;
    form.elements.enabled.checked = cfg.enabled;
    form.elements.keywords.value = cfg.keywords.join("\n");
  } finally {
    form.inert = false;
  }
}

catalogAction(byId("market-settings"), async data => {
  const input = {enabled:data.has("enabled"), hours:Number(data.get("hours")),
    keywords:data.get("keywords").split(/\r?\n/).map(word => word.trim()).filter(Boolean)};
  await api("/api/admin/market", {method:"POST", headers:workspaceHeaders(), body:JSON.stringify(input)});
  feedback("catalog-feedback","更新计划已保存。");
  loadMarket();
});
byId("market-refresh").onclick = async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api("/api/admin/market/refresh", {method:"POST", headers:workspaceHeaders()});
    feedback("catalog-feedback","已提交更新。");
  } catch (error) { feedback("catalog-feedback",error.message,true); }
  finally { button.disabled = false; }
};

byId("home-search").onclick = () => openView("image");
byId("home-online").onclick = () => {
  openView("image");
  byId("pick").focus();
};

function saveAiAsset(identity) {
  return api("/api/ai/library", {method:"POST", headers:workspaceHeaders(), body:JSON.stringify({id:identity})});
}
async function loadAiAssets() {
  try {
    const data = await api("/api/ai/library");
    label("ai-feedback", data.items.length ? "已入库 " + data.items.length + " 张" : "从图库选择图案，点击「加入 AI 素材库」即可在这里查看。");
    byId("ai-grid").replaceChildren(...data.items.map(item => {
      const card = element("li","card");
      const figure = element("figure");
      const image = element("img"); image.loading = "lazy"; image.alt = ""; image.src = "/api/thumb/" + item.id;
      figure.append(image);
      const body = element("div","card-body");
      body.append(element("p","file-name",item.path.split("/").pop()), catalogButton("移出素材库", async () => {
        try {
          await api("/api/ai/library", {method:"DELETE", headers:workspaceHeaders(), body:JSON.stringify({id:item.id})});
          await loadAiAssets();
        } catch (error) { feedback("ai-feedback",error.message,true); }
      }));
      card.append(figure, body); return card;
    }));
  } catch (error) { feedback("ai-feedback",error.message,true); }
}
byId("browse-files").onclick = () => openView("files");
byId("back-library").onclick = () => openView("gallery");
byId("ai-pick").onclick = () => openView("gallery");
byId("sign-out").onclick = async () => {
  await api("/api/account/logout", {method:"POST", headers:workspaceHeaders()});
  location.replace("/");
};
label("market-date", new Intl.DateTimeFormat("zh-CN",{dateStyle:"full"}).format(new Date()));
api("/api/account").then(account => {
  workspaceAccount = account;
  byId("catalog-open").hidden = account.role !== "admin";
  byId("detail-settings-open").hidden = account.role !== "admin";
  byId("rescan").hidden = account.role !== "admin";
  byId("sign-out").title = account.user + " · 退出";
});
showInspirations();
setInterval(() => { if (!document.hidden && state.view === "home") loadMarket(); }, 60000);
