"use strict";
let workspaceAccount = {};
let defaultCaseKeywords = [];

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

function loadMarket() {
  loadOverview();
  loadOperations();
}

async function loadMarketSettings() {
  loadPodSettings().catch(error => feedback("catalog-feedback",error.message,true));
  const form = byId("market-settings");
  form.inert = true;
  try {
    const cfg = await api("/api/admin/market");
    form.elements.hours.value = cfg.hours;
    form.elements.enabled.checked = cfg.enabled;
    defaultCaseKeywords = cfg.defaults;
    form.elements.keywords.value = (cfg.keywords.length ? cfg.keywords : defaultCaseKeywords).join("\n");
  } finally {
    form.inert = false;
  }
}
byId("trend-defaults").onclick = () => {
  byId("market-settings").elements.keywords.value = defaultCaseKeywords.join("\n");
};

catalogAction(byId("market-settings"), async data => {
  const input = {enabled:data.has("enabled"), hours:Number(data.get("hours")),
    keywords:data.get("keywords").split(/\r?\n/).map(word => word.trim()).filter(Boolean)};
  await api("/api/admin/market", {method:"POST", headers:workspaceHeaders(), body:JSON.stringify(input)});
  homeResponses.clear();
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
api("/api/account").then(account => {
  workspaceAccount = account;
  byId("catalog-open").hidden = account.role !== "admin";
  byId("trend-settings").hidden = account.role !== "admin";
  byId("detail-settings-open").hidden = account.role !== "admin";
  byId("rescan").hidden = account.role !== "admin";
  byId("sign-out").title = account.user + " · 退出";
});
setInterval(() => { if (!document.hidden && state.view === "home") loadMarket(); }, 60000);
