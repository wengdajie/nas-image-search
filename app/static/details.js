"use strict";

const detailFilters = byId("detail-filters");
const detailScanForm = byId("detail-scan-form");
const detailGroupForm = byId("detail-group-form");
const detailLabelForm = byId("detail-label-form");
const detailState = {page: 1, ticket: 0, groups: [], scope: "", editing: null, scanTimer: 0};

function detailPost(route, data) {
  return api("/api/admin/detail/" + route, {method: "POST", headers: workspaceHeaders(), body: JSON.stringify(data)});
}

function groupSelector(group, prefix, selected, emptyLabel) {
  const wrapper = element("label", "", group.name);
  const select = element("select");
  select.name = prefix + group.name;
  select.append(new Option(emptyLabel, ""), ...group.options.map(name => new Option(name, name)));
  select.value = group.options.includes(selected) ? selected : "";
  wrapper.append(select);
  return wrapper;
}

function detailBadges(item) {
  return [...Object.values(item.labels), ...item.tags].map(name => element("span", "detail-badge", name));
}

// Match the NAS's single render slot. Native browser formats still load directly.
const detailQueue = new Set();
let detailRendering = false;
function pumpDetailQueue() {
  if (detailRendering) return;
  for (const image of detailQueue) {
    detailQueue.delete(image);
    if (!image.isConnected) continue;
    detailObserver.unobserve(image);
    detailRendering=true;
    const release=()=>{
      image.removeEventListener("load",release);
      image.removeEventListener("error",release);
      detailRendering=false;
      pumpDetailQueue();
    };
    image.addEventListener("load",release);
    image.addEventListener("error",release);
    image.loading="eager";
    image.src=image.dataset.preview;
    return;
  }
}
const detailObserver=new IntersectionObserver(entries=>{
  for(const {target,isIntersecting} of entries){
    if(isIntersecting && target.isConnected) detailQueue.add(target);
    else detailQueue.delete(target);
  }
  pumpDetailQueue();
},{rootMargin:"120px"});
function detailImage(scope, item, filename, linkToOriginal) {
  const params = new URLSearchParams({scope, template: item.id, file: filename});
  const src = "/api/detail/preview?" + params;
  const frame = element(linkToOriginal ? "a" : "div", "detail-image");
  if (linkToOriginal) {
    frame.href = src;
    frame.target = "_blank";
    frame.rel = "noopener";
    frame.title = "在新标签页打开原尺寸预览";
  }
  const image = element("img");
  image.alt = filename;
  image.loading = "lazy";
  image.decoding = "async";
  const requestPreview=()=>{
    if(/\.(png|jpe?g|webp|gif|bmp|ico)$/i.test(filename)) image.src=src;
    else {
      image.dataset.preview=src;
      detailObserver.observe(image);
    }
  };
  let attempts = 0;
  image.onerror = () => {
    if (!image.isConnected) return;
    if (++attempts <= 4) {
      setTimeout(() => { if (image.isConnected) requestPreview(); }, attempts * 1800 + Math.random() * 600);
      return;
    }
    const retry = element("button", "text-button", "重新载入预览");
    retry.type = "button";
    retry.onclick = event => {
      event.preventDefault();
      attempts = 0;
      retry.replaceWith(image);
      requestPreview();
    };
    image.replaceWith(retry);
  };
  requestPreview();
  frame.append(image);
  return frame;
}

function detailTools(item,scope,tools,render,initial="") {
  const lens=item.name.includes("镜头");
  const parent=name=>name.includes("/") ? name.slice(0,name.lastIndexOf("/")) : ".";
  const groups=new Map();
  if(lens) for(const file of item.files) groups.set(parent(file),(groups.get(parent(file))||0)+1);
  const select=element("select");
  select.setAttribute("aria-label","镜头素材分类");
  select.append(new Option("全部镜头 · "+item.files.length,""));
  for(const [path,count] of groups) select.append(new Option((path==="."?"根目录":path)+" · "+count,path));
  select.value=initial;
  const link=element("a","button secondary");
  tools.replaceChildren();
  if(groups.size) tools.append(select);
  tools.append(link);
  select.onchange=()=>{
    const files=select.value ? item.files.filter(f=>parent(f)===select.value) : item.files;
    const count=lens ? files.length : files.filter(f=>/\.psd$/i.test(f)).length;
    link.textContent=lens ? "打包下载 · "+count : count ? "打包下载 PSD · "+count : "暂无 PSD";
    link.href="/api/detail/archive?"+new URLSearchParams({scope,template:item.id,kind:lens?"lens":"psd",group:select.value});
    if(!count) link.removeAttribute("href");
    render(files,select.value);
  };
  select.onchange();
}
function openDetail(item,group="") {
  const scope = detailState.scope;
  detailState.editing = {item, scope};
  label("detail-preview-title", item.name);
  label("detail-preview-meta", item.files.length + " 张图片 · 点击图片查看原尺寸预览");
  const isAdmin = workspaceAccount.role === "admin";
  detailLabelForm.hidden = !isAdmin;
  if (isAdmin) {
    byId("detail-label-groups").replaceChildren(...detailState.groups.map(group =>
      groupSelector(group, "group:", item.labels[group.name], "未分类")));
    detailLabelForm.elements.tags.value = item.tags.join("，");
    feedback("detail-label-status", "");
  }
  detailTools(item,scope,byId("detail-downloads"),files=>{
    label("detail-preview-meta",files.length+" 张图片 · 点击查看原尺寸预览");
    byId("detail-preview-images").replaceChildren(...files.map(filename => {
      const li = element("li");
      li.append(detailImage(scope, item, filename, true), element("span", "detail-filename", filename));
      return li;
    }));
  },group);
  byId("detail-preview-dialog").showModal();
}

function detailCard(item, scope) {
  const card = element("li", "detail-card");
  const title = element("button", "detail-title-link", item.name);
  title.type = "button";
  const head = element("header", "detail-card-head");
  head.append(title, element("span", "detail-count", item.files.length + " 张"));
  const mosaic = element("div", "detail-mosaic");
  mosaic.tabIndex = 0;
  mosaic.setAttribute("aria-label", item.name + "组合预览");
  const tools=element("div","detail-tools");
  detailTools(item,scope,tools,(files,group)=>{
    title.onclick=()=>openDetail(item,group);
    mosaic.replaceChildren(...files.slice(0,12).map(filename=>detailImage(scope,item,filename,false)));
    if (files.length>12) mosaic.append(catalogButton("查看全部 "+files.length+" 张",title.onclick));
  });
  const badges = element("div", "detail-badges");
  badges.append(...detailBadges(item));
  card.append(head, tools, mosaic, badges);
  return card;
}

async function loadDetails(page = detailState.page, refreshGroups = true) {
  const query = new URLSearchParams(new FormData(detailFilters));
  query.set("page", page);
  const ticket = ++detailState.ticket;
  try {
    const result = await api("/api/detail?" + query);
    if (ticket !== detailState.ticket) return;
    detailState.page = result.page;
    detailState.groups = result.groups;
    detailState.scope = result.scope;
    if (refreshGroups) {
      byId("detail-facets").replaceChildren(...result.groups.map(group =>
        groupSelector(group, "group:", query.get("group:" + group.name), "全部")));
    }
    byId("detail-grid").replaceChildren(...result.items.map(item => detailCard(item, result.scope)));
    const last = Math.max(1, Math.ceil(result.total / result.page_size));
    byId("detail-pager").hidden = last === 1;
    byId("detail-prev").disabled = result.page === 1;
    byId("detail-next").disabled = result.page === last;
    label("detail-page", result.page + " / " + last);
    feedback("detail-summary", result.total ? result.total + " 套模板"
      : result.configured ? "未找到匹配的模板" : "等待管理员设置目录并抓取模板");
  } catch (error) {
    if (ticket === detailState.ticket) feedback("detail-summary", error.message, true);
  }
}

detailFilters.onsubmit = event => { event.preventDefault(); loadDetails(1); };
byId("detail-prev").onclick = () => loadDetails(detailState.page - 1);
byId("detail-next").onclick = () => loadDetails(detailState.page + 1);

function addDetailGroup(group = {name: "", options: []}) {
  const line = element("div", "detail-group-row");
  const title = element("label", "", "分类名称");
  const name = element("input");
  name.name = "group-name"; name.value = group.name; name.required = true; name.maxLength = 60;
  title.append(name);
  const choices = element("label", "", "选项，每行一个");
  const options = element("textarea");
  options.name = "group-options"; options.value = group.options.join("\n"); options.required = true; options.rows = 2;
  choices.append(options);
  const remove = element("button", "text-button", "移除分类");
  remove.type = "button";
  remove.onclick = () => line.remove();
  line.append(title, choices, remove);
  byId("detail-group-rows").append(line);
}

function renderDetailScan(state, justStarted) {
  const button = detailScanForm.querySelector("button");
  button.disabled = state.running;
  if (state.running) {
    feedback("detail-scan-status", "正在抓取模板目录…");
    detailState.scanTimer = setTimeout(() => monitorDetailScan(true), 1000);
    return;
  }
  feedback("detail-scan-status", state.error || (justStarted ? "抓取完成。" : ""), Boolean(state.error));
  if (justStarted && !state.error) loadDetails(1);
}

async function monitorDetailScan(justStarted) {
  try { renderDetailScan(await api("/api/admin/detail"), justStarted); }
  catch (error) {
    feedback("detail-scan-status", error.message, true);
    detailScanForm.querySelector("button").disabled = false;
  }
}

byId("detail-settings-open").onclick = async () => {
  const dialog = byId("detail-settings-dialog");
  dialog.showModal();
  try {
    clearTimeout(detailState.scanTimer);
    const settings = await api("/api/admin/detail");
    detailScanForm.elements.source.value = settings.source;
    detailScanForm.elements.folder.value = settings.folder;
    renderDetailScan(settings, false);
    byId("detail-group-rows").replaceChildren();
    detailState.groups.forEach(addDetailGroup);
    feedback("detail-group-status", "");
  } catch (error) { feedback("detail-scan-status", error.message, true); }
};
detailScanForm.onsubmit = async event => {
  event.preventDefault();
  const button = detailScanForm.querySelector("button");
  button.disabled = true;
  try {
    await detailPost("scan", Object.fromEntries(new FormData(detailScanForm)));
    await monitorDetailScan(true);
  } catch (error) {
    feedback("detail-scan-status", error.message, true);
    button.disabled = false;
  }
};
byId("detail-group-add").onclick = () => addDetailGroup();
detailGroupForm.onsubmit = async event => {
  event.preventDefault();
  const button = detailGroupForm.querySelector("[type=submit]");
  button.disabled = true;
  try {
    const groups = [...byId("detail-group-rows").children].map(row => ({
      name: row.querySelector("input").value,
      options: row.querySelector("textarea").value.split("\n").map(value => value.trim()).filter(Boolean)
    }));
    const result = await detailPost("groups", {groups});
    byId("detail-group-rows").replaceChildren();
    result.groups.forEach(addDetailGroup);
    await loadDetails(1);
    feedback("detail-group-status", "分类已保存。");
  } catch (error) { feedback("detail-group-status", error.message, true); }
  finally { button.disabled = false; }
};

detailLabelForm.onsubmit = async event => {
  event.preventDefault();
  const {item, scope} = detailState.editing;
  const button = detailLabelForm.querySelector("button");
  button.disabled = true;
  try {
    const data = new FormData(detailLabelForm);
    const labels = Object.fromEntries([...data].filter(([name, value]) => name.startsWith("group:") && value)
      .map(([name, value]) => [name.slice(6), value]));
    const tags = data.get("tags").split(/[,，]/).map(tag => tag.trim()).filter(Boolean);
    await detailPost("labels", {id: item.id, scope, labels, tags});
    feedback("detail-label-status", "分类和标签已保存。");
    await loadDetails();
  } catch (error) { feedback("detail-label-status", error.message, true); }
  finally { button.disabled = false; }
};
byId("detail-preview-dialog").addEventListener("close", () => byId("detail-preview-images").replaceChildren());
