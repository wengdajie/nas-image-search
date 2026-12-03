"use strict";
let workspaceAccount = {};
let marketTicket = 0;

function workspaceHeaders() {
  return {"Content-Type":"application/json", "X-NAS-CSRF":workspaceAccount.csrf || ""};
}

async function loadMarket(region = byId("market-region").value) {
  const ticket = ++marketTicket;
  try {
    const data = await api("/api/market" + (region ? "?region=" + encodeURIComponent(region) : ""));
    if (ticket !== marketTicket) return;
    const select = byId("market-region");
    select.replaceChildren(...Object.entries(data.regions).map(([code,name]) => new Option(name, code)));
    select.value = data.region;
    for (const [source, feed] of Object.entries(data.feeds)) {
      const updated = feed.updated ? new Date(feed.updated * 1000).toLocaleString("zh-CN") + " 更新" : "";
      label(source + "-status", !feed.configured ? "等待管理员配置数据源" : feed.error
        ? [feed.error, updated].filter(Boolean).join(" · ") : updated || "等待首次同步");
      const list = byId(source + "-rows");
      list.replaceChildren(...feed.items.map((row, i) => {
        const li = element("li");
        const value = source === "pinterest" ? (row.growth == null ? "—" : row.growth === 10001 ? ">10000%" : (row.growth > 0 ? "+" : "") + row.growth + "%")
          : row.revenue == null ? "—" : new Intl.NumberFormat("zh-CN", {style:"currency",currency:"USD",maximumFractionDigits:0}).format(row.revenue);
        li.append(element("span", "rank-position", String(i + 1).padStart(2,"0")), element("span", "rank-name", row.name), element("strong", "rank-value", value));
        return li;
      }));
      if (feed.configured && feed.updated && !feed.items.length && !feed.error) label(source + "-status", updated + " · 暂无榜单数据");
    }
  } catch (error) {
    if (ticket !== marketTicket) return;
    if (region && error.status === 400) return loadMarket("");
    for (const source of ["pinterest","kalodata"]) label(source + "-status", error.message);
  }
}
async function loadMarketSettings() {
  const cfg = await api("/api/admin/market");
  const form = byId("market-settings");
  form.elements.hours.value = cfg.hours;
  for (const key of ["pinterest","kalodata"]) {
    const clear = form.elements["clear-" + key];
    clear.checked = false;
    clear.parentElement.hidden = !cfg.configured[key];
    form.elements[key].value = "";
    form.elements[key].placeholder = cfg.configured[key] ? "已配置，留空保留" : "未配置";
  }
  byId("market-countries").replaceChildren(...Object.entries(cfg.markets).map(([code,name]) => {
    const box = element("input");
    box.type = "checkbox"; box.name = "regions"; box.value = code; box.checked = cfg.regions.includes(code);
    const wrapper = element("label", "mockup-option"); wrapper.append(box, name);
    return wrapper;
  }));
}
catalogAction(byId("market-settings"), async data => {
  const input = {regions:data.getAll("regions"), hours:Number(data.get("hours"))};
  for (const key of ["pinterest","kalodata"]) {
    if (data.has("clear-" + key)) input[key] = "";
    else if (data.get(key).trim()) input[key] = data.get(key).trim();
  }
  await api("/api/admin/market", {method:"POST", headers:workspaceHeaders(), body:JSON.stringify(input)});
  await loadMarketSettings();
  await loadMarket("");
  feedback("catalog-feedback","更新计划已保存。");
});
byId("market-refresh").onclick = async event => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await api("/api/admin/market/refresh", {method:"POST", headers:workspaceHeaders()});
    feedback("catalog-feedback","已提交同步，首页将显示最新结果。");
  } catch (error) { feedback("catalog-feedback",error.message,true); }
  finally { button.disabled = false; }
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
byId("market-region").onchange = () => loadMarket();
byId("browse-files").onclick = () => openView("files");
byId("back-library").onclick = () => openView("gallery");
byId("ai-pick").onclick = () => openView("gallery");
document.querySelectorAll("[data-mode]").forEach(button => {button.onclick = () => openView(button.dataset.mode);});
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
loadMarket("");
setInterval(() => { if (!document.hidden && state.view === "home") loadMarket(); }, 60000);
