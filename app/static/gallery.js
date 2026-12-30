"use strict";

const byId = id => document.getElementById(id);
const results = document.querySelector(".results");
const state = {
  folder: null, folderLabel: null, page: 1, mode: "gallery", revision: 0, statusRequest: 0,
  signature: "", scanMessage: "", startingScan: false, running: false, connected: false,
  image: null, crop: null, match: "original", searchRequest: null, view: "home", referenceUrl: null,
  galleryFilters: {}, galleryRequest: null, assetPreview: 0, lastGalleryLoad: 0, paint: 0, webPreview: null
};

async function api(url, options) {
  return readApiResponse(await fetch(url, options));
}

async function readApiResponse(response) {
  if (response.status === 401) location.replace("/");
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    const error = new Error(payload.error || "请求失败，请稍后重试");
    error.status = response.status;
    error.searchStatus = payload.search_status;
    error.searchTiming = payload.timing_ms;
    throw error;
  }
  return response.json();
}

function label(id, value) {
  const node = byId(id);
  if (node.textContent !== value) node.textContent = value;
}

function feedback(id, message, error = false) {
  label(id, message);
  byId(id).dataset.error = error;
}

function fullPath(folder, path) {
  return folder === "." ? path : folder + "/" + path;
}

let toastTimer;
async function copyPath(path) {
  let message = "已复制相对路径";
  const oldFocus = document.activeElement;
  try {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(path);
    } else {
      const field = document.createElement("textarea");
      field.value = path;
      field.className = "copy-field";
      document.body.append(field);
      try {
        field.select();
        if (!document.execCommand("copy")) throw new Error("Copy unavailable");
      } finally {
        field.remove();
        oldFocus?.focus();
      }
    }
  } catch {
    message = "请手动复制相对路径";
    window.prompt(message, path);
  }
  byId("toast").hidden = false;
  label("toast", message);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { byId("toast").hidden = true; }, 1800);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

const dateLabel = new Intl.DateTimeFormat("zh-CN", {dateStyle:"medium", timeZone:"Asia/Shanghai"});

function openAsset(item, folder) {
  const ticket = ++state.assetPreview;
  const dialog = byId("asset-dialog");
  label("asset-title", item.name);
  label("asset-info", [
    item.format, item.width && item.height ? item.width + " × " + item.height + " px" : "",
    item.added_ms == null ? "" : "入库 " + dateLabel.format(item.added_ms)
  ].filter(Boolean).join(" · "));
  const stage = byId("asset-stage");
  const preview = element("img");
  preview.alt = item.name;
  preview.src = item.thumbnail;
  stage.replaceChildren(preview);
  feedback("asset-feedback", "正在加载大图…");
  const large = new Image();
  large.alt = item.name;
  large.onload = () => {
    if (ticket !== state.assetPreview) return;
    stage.replaceChildren(large);
    feedback("asset-feedback", "");
  };
  large.onerror = () => {
    if (ticket === state.assetPreview) feedback("asset-feedback", "大图无法预览，可下载原图。", true);
  };
  const assetId = item.thumbnail.split("/").pop();
  const art = fetch("/api/catalog/art/" + assetId, {headers: {"X-Search-Preview": "1"}}).then(async response => {
    if (!response.ok) throw new Error("无法读取预览图，请确认原文件仍可用。");
    const blob = await response.blob();
    if (ticket === state.assetPreview) {
      state.largeUrl = URL.createObjectURL(blob);
      large.src = state.largeUrl;
    }
    const file = new File([blob], item.name.replace(/\.[^.]+$/, "") + ".png", {type:"image/png"});
    const version = response.headers.get("X-Search-Preview");
    if (version) galleryPreviews.set(file, {assetId, version});
    return file;
  });
  art.catch(() => large.onerror());
  const actions = [byId("asset-similar"), byId("asset-remix")];
  for (const button of actions) {
    button.disabled = false;
    button.onclick = async () => {
      actions.forEach(node => node.disabled = true);
      try {
        const started = performance.now();
        const file = await art;
        if (!dialog.open || ticket !== state.assetPreview) return;
        dialog.close();
        await useReference(file, button === actions[0] ? "image" : "ai", started);
      } catch (error) {
        if (ticket === state.assetPreview) {
          feedback("asset-feedback", error.message, true);
          actions.forEach(node => node.disabled = false);
        }
      }
    };
  }
  byId("asset-download").href = "/api/files/download?" + new URLSearchParams({path:item.path});
  byId("asset-mockup").onclick = () => openMockups(item);
  const ai = byId("asset-ai");
  ai.disabled = false;
  ai.textContent = "加入 AI 素材库";
  ai.onclick = async () => {
    ai.disabled = true;
    try {
      await saveAiAsset(item.thumbnail.split("/").pop());
      ai.textContent = "已入库";
    } catch (error) { feedback("asset-feedback", error.message, true); ai.disabled = false; }
  };
  dialog.showModal();
}

byId("asset-dialog").addEventListener("close", () => {
  state.assetPreview++;
  if (state.largeUrl) URL.revokeObjectURL(state.largeUrl);
  state.largeUrl = null;
  byId("asset-stage").replaceChildren();
});

// Keep connections and Waitress workers available for searches while NAS disks are busy.
const pendingThumbs = new Set();
const activeThumbs = new Set();
const thumbObserver = new IntersectionObserver(entries => {
  for (const {target, isIntersecting} of entries) {
    if (isIntersecting && target.isConnected) pendingThumbs.add(target);
    else pendingThumbs.delete(target);
  }
  pumpThumbs();
}, { rootMargin: "240px" });

function pumpThumbs() {
  for (const image of pendingThumbs) {
    if (activeThumbs.size >= 2) break;
    pendingThumbs.delete(image);
    if (!image.isConnected) continue;
    thumbObserver.unobserve(image);
    activeThumbs.add(image);
    const attempt = Number(image.dataset.attempt || 0);
    image.onload = image.onerror = event => {
      activeThumbs.delete(image);
      if (event.type === "error" && attempt < 4) {
        image.dataset.attempt = attempt + 1;
        const paint = state.paint;
        setTimeout(() => {
          if (image.isConnected && paint === state.paint) thumbObserver.observe(image);
        }, 900 * 2 ** attempt + Math.random() * 350);
      }
      pumpThumbs();
    };
    image.src = image.dataset.thumb + (attempt ? "?retry=" + attempt : "");
  }
}

function stopThumbs() {
  state.paint++;
  thumbObserver.disconnect();
  thumbObserver.takeRecords();
  pendingThumbs.clear();
  for (const image of activeThumbs) {
    image.onload = image.onerror = null;
    image.removeAttribute("src");
  }
  activeThumbs.clear();
  if(state.view==="gallery") for(const img of document.querySelectorAll(".arrival-images img")) {
    if(!img.naturalWidth) thumbObserver.observe(img);
  }
}

function makeCard(item, folder, first, downloadOnly) {
  const path = fullPath(folder, item.path);
  const card = element("li", "card");
  const figure = element("figure");
  const image = element("img");
  image.fetchPriority = "low";
  image.decoding = "async";
  image.alt = "";
  image.dataset.thumb = item.thumbnail;
  thumbObserver.observe(image);
  const preview = element("button", "card-preview");
  preview.type = "button";
  preview.setAttribute("aria-label", "查看 " + item.name);
  preview.onclick = () => openAsset(item, folder);
  preview.append(image);
  figure.append(preview);
  const body = element("div", "card-body");
  const meta = element("div", "card-meta");
  meta.append(element("span", "format", item.format));
  if (item.width && item.height) meta.append(element("span", "dimension", item.width + " × " + item.height));
  if (item.score !== undefined) {
    if (first) card.classList.add("top-match");
    const score = element("span", "score", item.evidence === "print" ? "印花相似" : item.evidence === "region" ? "局部吻合" :
      item.evidence === "whole" ? "整体吻合" : item.evidence === "visual" ? "AI 相似" : item.score.toFixed(1) + "%");
    if (!item.evidence) score.setAttribute("aria-label", "相似度 " + score.textContent);
    figure.append(score);
  }
  const name = element("p", "file-name", item.name);
  name.title = path;
  const footer = element("div", "card-footer");
  const dir = element("span", "file-dir", item.path.slice(0, item.path.lastIndexOf("/") + 1) || "根目录");
  dir.title = path;
  const copy = element("button", "text-button copy", "复制路径");
  copy.type = "button";
  copy.setAttribute("aria-label", "复制 " + item.name + " 的路径");
  copy.addEventListener("click", () => copyPath(path));
  footer.append(dir, copy);
  body.append(meta, name);
  if (item.added_ms != null) body.append(element("time", "card-date", dateLabel.format(item.added_ms)));
  const actions = element("div", "card-actions");
  const link = element("a", "button secondary card-download", "下载原图");
  link.href = "/api/files/download?" + new URLSearchParams({path:item.path});
  link.setAttribute("aria-label", "下载 " + item.name);
  actions.append(link);
  if (!downloadOnly) {
    const mockup = element("button", "text-button mockup-link", "样机预览");
    mockup.type = "button";
    mockup.setAttribute("aria-label", "预览 " + item.name + " 的样机");
    mockup.onclick = () => openMockups(item);
    actions.append(mockup);
  }
  body.append(footer, actions);
  card.append(figure, body);
  return card;
}

function render(payload, search) {
  results.hidden = false;
  const filtered = !search && Object.values(state.galleryFilters).some(Boolean);
  label("results-title", payload.mode === "product" ? "可能的设计稿" : payload.mode === "original" ? "原稿候选" : search ? "相似素材" : filtered ? "筛选结果" : "全部素材");
  label("results-summary", search
    ? payload.items.length + " 个结果 · " + (payload.mode === "original" ? "仅显示可信匹配" : payload.mode === "product" ? "按印花纹理排序，仅供比对" : payload.visual ? "AI 与本地联合排序" : "按相似度排序") +
      " · 匹配 " + payload.elapsed_ms + " ms" + (payload.region_indexing ? " · 局部索引补建中" : "")
    : payload.total == null ? "本页 " + payload.items.length + " 张 · 还有更多素材"
    : payload.total + (filtered ? " 个匹配素材" : " 个已索引素材") + (payload.prefix ? " · 按编号前缀匹配" : ""));
  if (!search && payload.prefix) {
    const more = element("button", "text-button", "改用模糊匹配");
    more.type = "button";
    more.onclick = () => { byId("name-mode").value = "auto"; applyGalleryFilters(); };
    byId("results-summary").append("　", more);
  }
  byId("gallery-display").hidden = search;
  const grid = byId("grid");
  stopThumbs();
  const paint = state.paint;
  grid.replaceChildren();
  const batch = search ? 12 : payload.items.length || 1;
  function append(offset) {
    if (paint !== state.paint || grid.offsetParent === null) return;
    grid.append(...payload.items.slice(offset, offset + batch).map((item, index) =>
      makeCard(item, payload.folder, offset + index === 0, payload.mode === "original")));
    if (offset + batch < payload.items.length) requestAnimationFrame(() => append(offset + batch));
  }
  append(0);
  byId("empty").hidden = payload.items.length !== 0;
  label("empty-title", payload.mode === "product" ? "没有找到相近的竖版设计稿" : payload.mode === "original" ? "未找到可信的原稿" : search || filtered
    ? "索引中没有符合条件的结果" : state.running ? "正在建立索引" : "图库暂无可用素材");
  label("empty-description", payload.mode === "product" ? "请框选完整壳面，或切换「找原稿」查找整张商品图。" : payload.mode === "original" ? "可以框选主体图案后重试，或切换「找相似素材」。" : search || filtered
    ? "可以调整筛选条件或更换搜索内容。" : state.running ? "缩略图生成后会逐步显示。" :
    "请确认 Docker 项目中设置的图库目录，或点击「扫描更新」。");
  byId("pager").hidden = search || (payload.pages != null && payload.pages <= 1);
  byId("previous").disabled = payload.page <= 1;
  byId("next").disabled = payload.pages != null && payload.page >= payload.pages;
  if (!search) label("page-number", payload.pages == null ? "第 " + payload.page + " 页" : payload.page + " / " + payload.pages);
  results.setAttribute("aria-busy", "false");
}

function displayGalleryOptions() {
  const grid = byId("grid");
  grid.dataset.layout = state.view === "gallery" ? byId("gallery-layout").value : "search";
  grid.style.setProperty("--thumbnail-size", byId("gallery-scale").value + "px");
  grid.style.setProperty("--thumbnail-column", (Number(byId("gallery-scale").value) + 24) + "px");
}

const arrivals={slides:[],index:0,paused:matchMedia("(prefers-reduced-motion: reduce)").matches,loaded:0};
function showArrival(step=0) {
  const box=byId("arrival-banner"), n=arrivals.slides.length;
  if(!n || state.view!=="gallery") return;
  arrivals.index=(arrivals.index+step+n)%n;
  const slide=arrivals.slides[arrivals.index];
  const title=element("div","arrival-copy");
  const date=slide.date.slice(5).replace("-"," / ");
  const open=element("button","arrival-link","查看当日新增 →");
  open.onclick=()=>{
    byId("gallery-from").value=byId("gallery-until").value=slide.date;
    applyGalleryFilters();
  };
  title.append(element("small","","每日新增  /  近七日"),element("strong","",date),open);
  const photos=element("div","arrival-images");
  for(const item of slide.items){
    const button=element("button"),img=element("img");
    img.dataset.thumb=item.thumbnail;
    img.alt=item.name;
    thumbObserver.observe(img);
    button.onclick=()=>openAsset(item,slide.folder);
    button.append(img);
    photos.append(button);
  }
  const controls=element("div","arrival-controls");
  for(const [name,text,action] of [["上一组","‹",()=>showArrival(-1)],["下一组","›",()=>showArrival(1)]]){
    const button=element("button","",text);
    button.setAttribute("aria-label",name);
    button.onclick=action;
    controls.append(button);
  }
  const pause=element("button","",arrivals.paused?"播放":"暂停");
  pause.onclick=()=>{arrivals.paused=!arrivals.paused;pause.textContent=arrivals.paused?"播放":"暂停";};
  controls.append(pause);
  controls.hidden=n<2;
  for(const old of box.querySelectorAll("img")) thumbObserver.unobserve(old);
  box.replaceChildren(title,photos,controls);
}
async function loadArrivals() {
  const now=Date.now();
  if(now-arrivals.loaded<180000) {
    if(arrivals.slides.length && !byId("arrival-banner").childElementCount) showArrival();
    return;
  }
  arrivals.loaded=now;
  try{
    const {slides}=await api("/api/gallery/arrivals");
    arrivals.slides=slides;
    arrivals.index=0;
    if(!slides.length) byId("arrival-banner").replaceChildren();
    else showArrival();
  }catch{arrivals.loaded=0;}
}
setInterval(()=>{
  const box=byId("arrival-banner");
  if(state.view!=="gallery" || document.hidden || !box.offsetParent) return;
  loadArrivals();
  if(!arrivals.paused && arrivals.slides.length>1 && !box.matches(":hover,:focus-within")) showArrival(1);
},6500);

function renderGalleryDays() {
  const box = byId("gallery-days");
  const now = Date.now() + 8 * 3600000;
  const day = n => new Date(now - n * 86400000).toISOString().slice(0,10);
  const from = byId("gallery-from"), until = byId("gallery-until");
  const key = [day(0), from.value, until.value].join("/");
  if (box.dataset.key === key) return;
  box.dataset.key = key;
  const options = [["全部日期", "", ""], ["近 7 日", day(6), day(0)]];
  for (let n = 0; n < 7; n++) {
    options.push([n === 0 ? "今天" : n === 1 ? "昨天" : day(n).slice(5).replace("-", "/"), day(n), day(n)]);
  }
  box.replaceChildren(element("strong", "", "每日新增"), ...options.map(([name, first, last]) => {
    const button = element("button", "", name);
    button.type = "button";
    button.title = first || name;
    button.setAttribute("aria-pressed", String(from.value === first && until.value === last));
    button.onclick = () => {
      from.value = first;
      until.value = last;
      applyGalleryFilters();
    };
    return button;
  }));
}

function readGalleryFilters() {
  renderGalleryDays();
  const first = byId("gallery-from").value;
  const last = byId("gallery-until").value;
  const query = searchFilters();
  query.filename = byId("gallery-filename").value.trim();
  if (query.filename) query.name_mode = byId("name-mode").value;
  if (first && last && first > last) throw new Error("入库截止日期不能早于起始日期。");
  if (first) query.added_from = Date.parse(first + "T00:00:00+08:00");
  if (last) query.added_until = Date.parse(last + "T00:00:00+08:00") + 86400000;
  return query;
}

async function showGallery(page = 1) {
  if (state.view !== "gallery") return;
  results.hidden = false;
  byId("gallery-display").hidden = false;
  state.searchRequest?.abort();
  state.mode = "gallery";
  state.galleryRequest?.abort();
  const controller = new AbortController();
  state.galleryRequest = controller;
  const revision = ++state.revision;
  state.lastGalleryLoad = performance.now();
  try {
    const query = new URLSearchParams({...state.galleryFilters, quick:1, page, order: byId("gallery-order").value,
      page_size: byId("gallery-page-size").value});
    const payload = await api("/api/gallery?" + query, { signal: controller.signal, priority: "high" });
    if (revision !== state.revision || (state.folder !== null && payload.folder !== state.folder)) return;
    state.folder = payload.folder;
    if (payload.pages != null && page > payload.pages) {
      await showGallery(payload.pages);
      return;
    }
    state.page = page;
    render(payload, false);
  } catch (error) {
    if (revision === state.revision && error.name !== "AbortError") {
      label("results-summary", error.message);
      results.setAttribute("aria-busy", "false");
    }
  } finally {
    if (state.galleryRequest === controller) state.galleryRequest = null;
  }
}

function resetReference() {
  state.image = null;
  state.crop = null;
  state.webPreview = null;
  byId("online-image-tools").hidden = true;
  byId("lens-reference").hidden = true;
  byId("crop-open").hidden = true;
  byId("crop-clear").hidden = true;
  releaseReferenceUrl();
  byId("reference-empty").hidden = false;
  byId("reference").hidden = true;
  byId("reference").removeAttribute("src");
  label("reference-name", "");
  feedback("search-feedback", "");
}

function scanControls() {
  byId("rescan").disabled = !state.connected || state.startingScan || state.running;
}

function applyStatus(value) {
  if (state.view === "gallery") renderGalleryDays();
  state.searchReady = value.search_ready;
  document.querySelector('[data-match="product"]').hidden = value.print_search === false;
  const changedFolder = state.folder !== null && value.folder !== state.folder;
  const signature = [value.folder, value.status, value.indexed, value.finished_at].join("|");
  state.folder = value.folder;
  state.folderLabel = value.folder_label;
  label("scope", value.folder_label);
  if (changedFolder) {
    state.mode = "gallery";
    state.page = 1;
    state.revision++;
    state.galleryRequest?.abort();
    stopThumbs();
    byId("grid").replaceChildren();
    byId("pager").hidden = true;
    byId("empty").hidden = true;
    results.hidden = state.view !== "gallery";
    label("results-title", "全部素材");
    label("results-summary", "正在载入图库");
    results.setAttribute("aria-busy", "true");
    resetReference();
  }
  state.connected = true;
  state.running = value.running;
  scanControls();
  const labels = { idle: "索引待更新", scanning: "正在扫描", complete: "索引已更新",
    partial: "扫描部分完成", failed: "扫描失败" };
  byId("index-state").dataset.state = value.status;
  label("index-state", labels[value.status]);
  const scanText = {prepare:"正在准备索引", finalize:"正在整理索引与缩略图",
    discover:"发现 " + (value.discovered || 0).toLocaleString("zh-CN") + " 个支持的文件",
    compare:"已发现 " + (value.discovered || 0).toLocaleString("zh-CN") + " 项，正在比对索引",
    index: value.to_process == null ? "" : "处理 " + value.processed.toLocaleString("zh-CN") +
      " / " + value.to_process.toLocaleString("zh-CN") + " 个待更新文件"};
  const statusText = value.running ? (scanText[value.phase] || "已检查 " + value.checked + " 项") +
    " · 已索引 " + value.indexed + " 项" + (value.phase === "index" && value.rate ? " · " + value.rate + " 项/秒" : "") :
    "已索引 " + value.indexed + " 个素材" +
    (value.finished_at && value.status !== "failed" ? " · " +
       new Date(value.finished_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) + " 更新" : "");
  label("scan-details", (value.version ? value.version + " · " : "") + statusText);
  byId("scope").title = value.library_path || "路径由 Docker 项目配置管理";
  const problems = value.failed + (value.scan_failures || 0);
  byId("errors").hidden = problems === 0;
  label("errors", "查看 " + problems + " 项扫描问题");
  if (value.message || (state.scanMessage && byId("scan-feedback").textContent === state.scanMessage)) {
    feedback("scan-feedback", value.message, Boolean(value.message));
  }
  state.scanMessage = value.message;
  if (state.view !== "gallery" || signature === state.signature) return;
  if (!changedFolder && (state.galleryRequest ||
      (state.running && (state.page !== 1 || performance.now() - state.lastGalleryLoad < 30000)))) return;
  state.signature = signature;
  showGallery(state.page);
}

async function poll() {
  if (state.startingScan) return;
  const id = ++state.statusRequest;
  try {
    const value = await api("/api/status");
    if (id === state.statusRequest) applyStatus(value);
  } catch {
    if (id !== state.statusRequest) return;
    state.connected = false;
    scanControls();
    byId("index-state").dataset.state = "failed";
    label("index-state", "连接中断");
  }
}

async function startScan() {
  if (state.startingScan) return;
  state.startingScan = true;
  state.statusRequest++;
  scanControls();
  feedback("scan-feedback", "");
  try {
    const value = await api("/api/scan", { method: "POST",
      headers: workspaceHeaders(), body: "{}" });
    applyStatus(value);
  } catch (error) {
    feedback("scan-feedback", error.message, true);
  } finally {
    state.startingScan = false;
    scanControls();
    schedulePoll();
  }
}

function searchFilters() {
  return {folder: byId("search-folder").value.trim(), format: byId("search-format").value,
    category: byId("search-size").value};
}

function releaseReferenceUrl() {
  if (state.referenceUrl) URL.revokeObjectURL(state.referenceUrl);
  state.referenceUrl = null;
}

const galleryPreviews = new WeakMap();

async function submitSearch(form, file, signal, metrics) {
  const preview = galleryPreviews.get(file);
  if (preview) {
    form.set("asset_id", preview.assetId);
    form.set("asset_version", preview.version);
    try {
      metrics.values.uploadBytes = 0;
      return await api("/api/search", {method:"POST", body:form, signal});
    } catch (error) {
      if (error.searchStatus !== "preview_expired" || signal.aborted) throw error;
      galleryPreviews.delete(file);
      form.delete("asset_id");
      form.delete("asset_version");
    }
  }
  form.set("image", file, file.name || "clipboard.png");
  metrics.values.uploadBytes = file.size;
  return api("/api/search", {method:"POST", body:form, signal});
}

// Per-request diagnostics stay in this tab. No URLs, tickets or image identifiers.
function searchMetrics(started, revision) {
  const values = { polls: 0 };
  const elapsed = () => Math.round(performance.now() - started);
  function report() {
    if (revision !== state.revision) return;
    results.searchMetrics = {...values};
    results.dispatchEvent(new CustomEvent("nas-search-metrics", {detail: results.searchMetrics}));
  }
  function rendered(payload, final) {
    if (payload.items.length) values.firstCandidates ??= elapsed();
    if (final) {
      Object.assign(values, { final: elapsed(), status: payload.search_status,
        server: payload.timing_ms, counts: payload.counts, visual: payload.visual_status });
    }
    report();
    const paint = state.paint;
    requestAnimationFrame(() => {
      if (paint !== state.paint || revision !== state.revision) return;
      const images = [...byId("grid").querySelectorAll("figure img")].filter(img => {
        const box = img.getBoundingClientRect();
        return box.top < innerHeight && box.bottom > 0;
      });
      let pending = images.length;
      for (const img of images) {
        const decoded = () => {
          if (paint !== state.paint || revision !== state.revision) return;
          values.firstThumbnail ??= elapsed();
          if (--pending === 0 && final) values.firstScreen = elapsed();
          report();
        };
        const loaded = () => img.decode ? img.decode().then(decoded, () => {}) : decoded();
        if (img.complete && img.naturalWidth) loaded();
        else img.addEventListener("load", loaded, {once:true});
      }
    });
  }
  return {values, elapsed, rendered, report};
}

async function search(file, crop = null, started = performance.now()) {
  if (!file) return;
  const isNewFile = file !== state.image;
  const preview = byId("reference");
  if (isNewFile) {
    state.webPreview = null;
    byId("lens-reference").hidden = true;
    releaseReferenceUrl();
    preview.removeAttribute("src");
    preview.hidden = true;
    byId("reference-empty").hidden = false;
    if (/^image\/(png|jpeg|webp|gif|bmp|x-icon)$/.test(file.type)) {
      state.referenceUrl = URL.createObjectURL(file);
      preview.src = state.referenceUrl;
      preview.hidden = false;
      byId("reference-empty").hidden = true;
    }
  }
  label("reference-name", file.name || "剪贴板图片");
  if (file.size >= 32 * 1024 ** 2) {
    feedback("search-feedback", "参考图上传上限为 32 MB", true);
    return;
  }
  const revision = ++state.revision;
  const metrics = searchMetrics(started, revision);
  state.image = file;
  state.crop = crop;
  byId("online-image-tools").hidden = false;
  if (state.referenceUrl) {
    byId("lens-reference").href = state.referenceUrl;
    byId("lens-reference").download = file.name || "reference.png";
    byId("lens-reference").hidden = false;
  }
  state.searchRequest?.abort();
  const controller = new AbortController();
  state.searchRequest = controller;
  state.mode = "search";
  byId("crop-open").hidden = true;
  byId("crop-clear").hidden = true;
  feedback("search-feedback", state.match === "product" ? "正在定位壳面并比对印花…" : state.match === "original" ? "正在查找原稿…" : "正在查找相似素材…");
  results.hidden = true;
  results.setAttribute("aria-busy", "true");
  const form = new FormData();
  form.set("mode", state.match);
  form.set("progressive", "1");
  if (state.referenceUrl) form.set("preview", "0");
  if (crop) form.set("crop", JSON.stringify(crop));
  try {
    while (!state.connected || state.searchReady === false) {
      if (!state.connected) feedback("search-feedback", "正在连接图库…");
      const info = await api("/api/status", {signal:controller.signal});
      if (controller.signal.aborted || revision !== state.revision) return;
      applyStatus(info);
      if (controller.signal.aborted || revision !== state.revision) return;
      if (info.search_ready !== false) break;
      feedback("search-feedback", "正在装载检索索引 · " + info.search_loaded + " / " + info.indexed);
      await new Promise(resolve => setTimeout(resolve, 1200));
      if (controller.signal.aborted || revision !== state.revision) return;
    }
    metrics.values.beforePost = metrics.elapsed();
    let payload = await submitSearch(form, file, controller.signal, metrics);
    metrics.values.firstResponse = metrics.elapsed();
    let displayed = 0;
    while (payload.ticket) {
      if (controller.signal.aborted || revision !== state.revision) return;
      if (payload.partial && payload.partial.items.length > displayed) {
        render(payload.partial, true);
        metrics.rendered(payload.partial, false);
        displayed = payload.partial.items.length;
      }
      feedback("search-feedback", displayed ? "已显示候选，正在核对局部图案…" : "正在匹配参考图…");
      // Keep the old polling cadence on long jobs, but allow a pending GET
      // to return immediately on completion during the first two intervals.
      const wait = metrics.values.polls < 2;
      await new Promise(resolve => setTimeout(resolve, (displayed ? 600 : 350) - (wait ? 200 : 0)));
      if (controller.signal.aborted) return;
      metrics.values.polls++;
      payload = await api("/api/search/jobs/" + encodeURIComponent(payload.ticket) + (wait ? "?wait=1" : ""),
        {signal:controller.signal});
    }
    if (revision !== state.revision) return;
    if (payload.folder !== state.folder) {
      feedback("search-feedback", "扫描范围已切换，请重新选择参考图", true);
      await poll();
      return;
    }
    if (payload.preview) {
      state.webPreview = payload.preview;
      byId("lens-reference").href = payload.preview;
      byId("lens-reference").download = "reference.png";
      byId("lens-reference").hidden = false;
      if (!state.referenceUrl) preview.src = payload.preview;
      preview.hidden = false;
      byId("reference-empty").hidden = true;
    }
    byId("crop-open").hidden = false;
    byId("crop-clear").hidden = !crop;
    const locationHint = { missing: "未能定位壳面，请框选完整手机壳", manual: "已使用框选的壳面",
      layout: "已按样机机位定位壳面", edges: "已自动定位壳面，可框选修正", portrait: "按竖版壳面比对" };
    feedback("search-feedback", locationHint[payload.print_location] || (crop ? "在所选区域内匹配" : "使用完整参考图"));
    render(payload, true);
    metrics.rendered(payload, true);
  } catch (error) {
    Object.assign(metrics.values, { status: error.searchStatus || error.name, server: error.searchTiming,
      final: metrics.elapsed() });
    metrics.report();
    if (revision !== state.revision || error.name === "AbortError") return;
    feedback("search-feedback", error.message, true);
    results.setAttribute("aria-busy", "false");
  } finally {
    if (state.searchRequest === controller) state.searchRequest = null;
  }
}

async function useReference(file, view, started = performance.now()) {
  await openView(view);
  if (state.view !== view) return;
  if (view === "image") {
    state.match = "similar";
    document.querySelectorAll("[data-match]").forEach(node =>
      node.setAttribute("aria-pressed", String(node.dataset.match === "similar")));
    await search(file, null, started);
  } else if (view === "mockups") {
    await studioUpload(file);
  } else if (view === "ai" && aiState.catalog?.tools.fission) {
    remixArtwork(file);
  }
}

function openView(view) {
  if (view === state.view) return;
  if (view === "settings" && workspaceAccount.role !== "admin") return;
  state.view = view;
  for (const button of document.querySelectorAll("[data-view]")) {
    const section = view === "files" ? "gallery" : view;
    button.setAttribute("aria-pressed", String(button.dataset.view === section));
  }
  for (const name of ["home", "ai", "details", "mockups"]) byId(name + "-workspace").hidden = view !== name;
  byId("catalog-dialog").hidden = view !== "settings";
  byId("search-workspace").hidden = !["image","gallery"].includes(view);
  byId("library-heading").hidden = view !== "gallery";
  byId("drop-zone").hidden = view !== "image";
  for (const control of ["gallery-source","search-filters","scan-feedback"]) byId(control).hidden = view !== "gallery";
  stopThumbs();
  byId("file-workspace").hidden = view !== "files";
  state.searchRequest?.abort();
  state.galleryRequest?.abort();
  state.revision++;
  if (view === "home") { loadMarket(); return; }
  if (view === "ai") { loadAiAssets(); return loadAiWorkflows(); }
  if (view === "mockups") return openMockupStudio();
  if (view === "details") { loadDetails(); return; }
  if (view === "settings") { openSettings(); return; }
  if (view === "files") {
    document.dispatchEvent(new Event("manager:open"));
    return;
  }
  results.hidden = view !== "gallery";
  byId("gallery-display").hidden = view !== "gallery";
  byId("gallery-filter-feedback").hidden = view !== "gallery";
  for (const control of document.querySelectorAll("[data-gallery-only]")) control.hidden = view !== "gallery";
  displayGalleryOptions();
  if (!catalogState.loaded) refreshCatalog().catch(() => {});
  resetReference();
  if (view === "gallery") {
    loadArrivals();
    try {
      state.galleryFilters = readGalleryFilters();
      feedback("gallery-filter-feedback", "");
    } catch (error) { feedback("gallery-filter-feedback", error.message, true); }
    showGallery(1);
  }
}

for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => openView(button.dataset.view));
}
for (const button of document.querySelectorAll("[data-match]")) {
  button.addEventListener("click", () => {
    if (button.dataset.match === state.match) return;
    state.match = button.dataset.match;
    document.querySelectorAll("[data-match]").forEach(option => {
      option.setAttribute("aria-pressed", String(option === button));
    });
    if (state.image) search(state.image, state.crop);
  });
}
function applyGalleryFilters() {
  if (state.view !== "gallery") return;
  try {
    state.galleryFilters = readGalleryFilters();
    state.page = 1;
    feedback("gallery-filter-feedback", "");
    results.setAttribute("aria-busy", "true");
    stopThumbs();
    byId("grid").replaceChildren();
    byId("empty").hidden = byId("pager").hidden = true;
    label("results-summary", "正在筛选…");
    showGallery(1);
  } catch (error) { feedback("gallery-filter-feedback", error.message, true); }
}
byId("search-filters").addEventListener("submit", event => {
  event.preventDefault();
  applyGalleryFilters();
});
const filenameInput = byId("gallery-filename");
byId("search-filters").addEventListener("change", event => {
  if (event.target !== filenameInput) applyGalleryFilters();
});
filenameInput.addEventListener("input", () => {
  if (!filenameInput.value && state.galleryFilters.filename) applyGalleryFilters();
});

byId("lens-google").addEventListener("click", event => {
  const reference = state.image;
  if (!reference || !["image/png","image/jpeg","image/webp"].includes(reference.type)) return;
  const transfer = new DataTransfer();
  transfer.items.add(reference);
  const form = element("form");
  form.action = "https://lens.google.com/v3/upload?hl=zh-CN";
  form.method = "POST";
  form.enctype = "multipart/form-data";
  form.target = "_blank";
  form.rel = "noopener noreferrer";
  const file = element("input");
  file.type = "file";
  file.name = "encoded_image";
  file.files = transfer.files;
  form.hidden = true;
  form.append(file);
  document.body.append(form);
  event.preventDefault();
  form.submit();
  setTimeout(() => form.remove(), 1000);
});

const cropDialog = byId("crop-dialog");
const cropForm = cropDialog.querySelector("form");
const cropFields = ["left", "top", "right", "bottom"].map(name => cropForm.elements.namedItem(name));
const cropStage = byId("crop-stage");
let cropStart = null;

function drawCrop() {
  const [x, y, right, bottom] = cropFields.map(input => input.valueAsNumber);
  const box = byId("crop-box");
  box.hidden = !cropFields.every(input => input.validity.valid) || right <= x || bottom <= y;
  if (!box.hidden) Object.assign(box.style, {
    left: x + "%", top: y + "%", width: (right - x) + "%", height: (bottom - y) + "%"
  });
}

byId("crop-open").addEventListener("click", () => {
  byId("crop-image").src = byId("reference").src;
  (state.crop || [0, 0, 1, 1]).forEach((value, index) => { cropFields[index].value = Math.round(value * 100); });
  feedback("crop-error", "");
  drawCrop();
  cropDialog.showModal();
});
byId("crop-cancel").addEventListener("click", () => cropDialog.close());
byId("crop-clear").addEventListener("click", () => search(state.image));
cropForm.addEventListener("input", drawCrop);
cropForm.addEventListener("submit", event => {
  event.preventDefault();
  const crop = cropFields.map(input => input.valueAsNumber);
  if (crop[2] - crop[0] < 2 || crop[3] - crop[1] < 2) {
    feedback("crop-error", "选区的宽度和高度都至少需要 2%。", true);
    return;
  }
  cropDialog.close();
  search(state.image, crop.map(value => value / 100));
});

function cropPoint(event) {
  const {x, y, width, height} = cropStage.getBoundingClientRect();
  return [(event.clientX - x) / width, (event.clientY - y) / height]
    .map(value => Math.min(100, Math.max(0, Math.round(value * 100))));
}
cropStage.addEventListener("pointerdown", event => {
  if (!event.isPrimary || event.button !== 0) return;
  cropStart = cropPoint(event);
  cropStage.setPointerCapture(event.pointerId);
});
cropStage.addEventListener("pointermove", event => {
  if (!cropStart || !cropStage.hasPointerCapture(event.pointerId)) return;
  const [x, y] = cropPoint(event);
  const [startX, startY] = cropStart;
  [Math.min(x, startX), Math.min(y, startY), Math.max(x, startX), Math.max(y, startY)]
    .forEach((value, index) => { cropFields[index].value = value; });
  drawCrop();
});
cropStage.addEventListener("lostpointercapture", () => { cropStart = null; });
byId("rescan").addEventListener("click", startScan);
byId("previous").addEventListener("click", () => showGallery(state.page - 1));
byId("next").addEventListener("click", () => showGallery(state.page + 1));
byId("gallery-layout").addEventListener("change", displayGalleryOptions);
byId("gallery-scale").addEventListener("input", displayGalleryOptions);
byId("gallery-page-size").addEventListener("change", () => showGallery(1));
byId("errors").addEventListener("click", async () => {
  try {
    const payload = await api("/api/errors");
    const folder = state.folder;
    const items = [...(payload.scan || []), ...payload.items].map(item => {
      const li = element("li");
      li.append(element("strong", "", (item.path === "." ? state.folderLabel : fullPath(folder, item.path))), document.createElement("br"), item.error);
      return li;
    });
    byId("error-list").replaceChildren(...items);
    byId("error-dialog").showModal();
  } catch (error) {
    feedback("scan-feedback", error.message, true);
  }
});
byId("pick").addEventListener("click", () => byId("image").click());
byId("image").addEventListener("change", event => {
  search(event.target.files[0]);
  event.target.value = "";
});
document.addEventListener("paste", event => {
  if (state.view !== "image") return;
  if (event.target.closest?.("input, textarea, [contenteditable]")) return;
  const file = Array.from(event.clipboardData?.items || []).find(item => item.type.startsWith("image/"))?.getAsFile();
  if (file) {
    event.preventDefault();
    search(file);
  }
});
const dropZone = byId("drop-zone");
dropZone.addEventListener("dragover", event => {
  event.preventDefault();
  if (state.view === "image") dropZone.classList.add("dragging");
});
dropZone.addEventListener("dragleave", event => {
  if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove("dragging");
});
dropZone.addEventListener("drop", event => {
  event.preventDefault();
  dropZone.classList.remove("dragging");
  if (state.view === "image") search(event.dataTransfer.files[0]);
});

let pollTimer;
function schedulePoll(delay) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    await poll();
    schedulePoll();
  }, delay ?? (document.hidden ? 25000 : !state.connected ? 2500 : state.running ? 5000 : 12000));
}

document.addEventListener("visibilitychange", () => schedulePoll(document.hidden ? 25000 : 0));
schedulePoll(0);
