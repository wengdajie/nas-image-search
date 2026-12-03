"use strict";

const byId = id => document.getElementById(id);
const results = document.querySelector(".results");
const state = {
  folder: null, folderLabel: null, page: 1, mode: "gallery", revision: 0, statusRequest: 0,
  signature: "", scanMessage: "", startingScan: false, running: false, connected: false,
  image: null, crop: null, match: "original", searchRequest: null, view: "home", semantic: null
};

async function api(url, options) {
  const response = await fetch(url, options);
  if (response.status === 401) location.replace("/");
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    const error = new Error(payload.error || "请求失败，请稍后重试");
    error.status = response.status;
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

function makeCard(item, folder, first, natural) {
  const path = fullPath(folder, item.path);
  const card = element("li", "card");
  const figure = element("figure");
  const image = element("img");
  image.loading = "lazy";
  image.decoding = "async";
  image.alt = "";
  image.src = item.thumbnail;
  figure.append(image);
  const body = element("div", "card-body");
  const meta = element("div", "card-meta");
  meta.append(element("span", "format", item.format));
  if (item.width && item.height) meta.append(element("span", "dimension", item.width + " × " + item.height));
  if (item.score !== undefined) {
    if (first) card.classList.add("top-match");
    const score = element("span", "score", item.score.toFixed(1) + (natural ? "" : "%"));
    score.setAttribute("aria-label", (natural ? "语义相关分 " : "相似度 ") + score.textContent);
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
  const mockup = element("button", "text-button mockup-link", "样机预览");
  mockup.type = "button";
  mockup.setAttribute("aria-label", "预览 " + item.name + " 的样机");
  mockup.addEventListener("click", () => openMockups(item));
  const add = element("button", "text-button mockup-link", "加入 AI 素材库");
  add.type = "button";
  add.onclick = async () => {
    add.disabled = true;
    try {
      await saveAiAsset(item.thumbnail.split("/").pop());
      add.textContent = "已入库";
    } catch (error) { add.textContent = error.message; add.disabled = false; }
  };
  body.append(meta, name, footer, mockup, add);
  card.append(figure, body);
  return card;
}

function render(payload, search, natural = false) {
  label("results-title", natural ? "语义搜索结果" : payload.mode === "original" ? "原稿候选" : search ? "相似素材" : "全部素材");
  label("results-summary", search
    ? payload.items.length + " 个结果 · " + (natural ? "按语义相关度排序" : "按相似度排序") + " · 匹配 " + payload.elapsed_ms + " ms"
    : payload.total + " 个已索引素材");
  byId("show-gallery").hidden = !search;
  byId("gallery-order").disabled = search;
  byId("grid").replaceChildren(...payload.items.map((item, index) => makeCard(item, payload.folder, index === 0, natural)));
  byId("empty").hidden = payload.items.length !== 0;
  label("empty-title", search || Object.values(searchFilters()).some(Boolean)
    ? "索引中没有符合条件的结果" : state.running ? "正在建立索引" : "图库暂无可用素材");
  label("empty-description", search || Object.values(searchFilters()).some(Boolean)
    ? "可以调整筛选条件或更换搜索内容。" : state.running ? "缩略图生成后会逐步显示。" :
    "请确认 Docker 项目中设置的图库目录，或点击「扫描更新」。");
  byId("pager").hidden = search || payload.pages <= 1;
  byId("previous").disabled = payload.page <= 1;
  byId("next").disabled = payload.page >= payload.pages;
  if (!search) label("page-number", payload.page + " / " + payload.pages);
  results.setAttribute("aria-busy", "false");
}

async function showGallery(page = 1) {
  state.searchRequest?.abort();
  state.mode = "gallery";
  const revision = ++state.revision;
  try {
    const query = new URLSearchParams({...searchFilters(), page, order: byId("gallery-order").value});
    const payload = await api("/api/gallery?" + query);
    if (revision !== state.revision || payload.folder !== state.folder) return;
    if (page > payload.pages) {
      await showGallery(payload.pages);
      return;
    }
    state.page = page;
    render(payload, false);
  } catch (error) {
    if (revision === state.revision) {
      label("results-summary", error.message);
      results.setAttribute("aria-busy", "false");
    }
  }
}

function resetReference() {
  state.image = null;
  state.crop = null;
  byId("crop-open").hidden = true;
  byId("crop-clear").hidden = true;
  byId("reference-panel").hidden = true;
  byId("reference").hidden = true;
  byId("reference").removeAttribute("src");
  label("reference-name", "");
  feedback("search-feedback", "");
}

function scanControls() {
  byId("rescan").disabled = !state.connected || state.startingScan || state.running;
}

function applyStatus(value) {
  if (value.semantic) {
    state.semantic = value.semantic;
    const {state: phase, indexed, downloaded_mb: downloaded} = value.semantic;
    const messages = {
      disabled: "在项目中设置 NAS_SEMANTIC_SEARCH=1 后启用。",
      loading: "正在准备本地图文模型 · " + (downloaded || 0) + " / 191 MB",
      indexing: "正在建立语义索引 · 已处理 " + indexed + " 张。",
      ready: "本地语义索引 · 已处理 " + indexed + " 张。",
      error: "语义索引暂不可用，服务会重试。请检查 NAS 的模型下载网络及存储。"
    };
    label("semantic-status", messages[phase] || "");
    byId("text-submit").disabled = indexed === 0;
  }
  const changedFolder = value.folder !== state.folder || value.folder_label !== state.folderLabel;
  const signature = [value.folder, value.status, value.updated, value.indexed, value.finished_at].join("|");
  if (changedFolder) {
    state.folder = value.folder;
    state.folderLabel = value.folder_label;
    state.mode = "gallery";
    state.page = 1;
    state.revision++;
    label("scope", value.folder_label);
    byId("scope").title = "路径由 Docker 项目配置管理";
    byId("grid").replaceChildren();
    byId("pager").hidden = true;
    byId("empty").hidden = true;
    byId("show-gallery").hidden = true;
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
  const statusText = value.running ? "已检查 " + value.checked + " 项" :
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
  if (["gallery","image","text"].includes(state.view) && state.mode === "gallery" && signature !== state.signature) showGallery(state.page);
  state.signature = signature;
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

async function search(file, crop = null) {
  if (!file) return;
  byId("reference-panel").hidden = false;
  label("reference-name", file.name || "剪贴板图片");
  if (!state.connected) {
    feedback("search-feedback", "正在连接图库，请稍后重试", true);
    return;
  }
  if (file.size >= 32 * 1024 ** 2) {
    feedback("search-feedback", "参考图上传上限为 32 MB", true);
    return;
  }
  const revision = ++state.revision;
  state.image = file;
  state.crop = crop;
  state.searchRequest?.abort();
  const controller = new AbortController();
  state.searchRequest = controller;
  state.mode = "search";
  byId("reference").hidden = true;
  byId("crop-open").hidden = true;
  byId("crop-clear").hidden = true;
  feedback("search-feedback", state.match === "original" ? "正在查找原稿…" : "正在查找相似素材…");
  results.setAttribute("aria-busy", "true");
  const form = new FormData();
  form.set("image", file, file.name || "clipboard.png");
  form.set("mode", state.match);
  Object.entries(searchFilters()).forEach(([name, value]) => form.set(name, value));
  if (crop) form.set("crop", JSON.stringify(crop));
  try {
    const payload = await api("/api/search", { method: "POST", body: form, signal: controller.signal });
    if (revision !== state.revision) return;
    if (payload.folder !== state.folder) {
      feedback("search-feedback", "扫描范围已切换，请重新选择参考图", true);
      await poll();
      return;
    }
    byId("reference").src = payload.preview;
    byId("reference").hidden = false;
    byId("crop-open").hidden = false;
    byId("crop-clear").hidden = !crop;
    feedback("search-feedback", crop ? "在所选区域内匹配" : "使用完整参考图");
    render(payload, true);
  } catch (error) {
    if (revision !== state.revision || error.name === "AbortError") return;
    feedback("search-feedback", error.message, true);
    showGallery(state.page);
  } finally {
    if (state.searchRequest === controller) state.searchRequest = null;
  }
}

function openView(view) {
  if (view === state.view) return;
  state.view = view;
  for (const button of document.querySelectorAll("[data-view]")) {
    const section = view === "text" ? "image" : view === "files" ? "gallery" : view;
    button.setAttribute("aria-pressed", String(button.dataset.view === section));
  }
  byId("home-workspace").hidden = view !== "home";
  byId("ai-workspace").hidden = view !== "ai";
  byId("details-workspace").hidden = view !== "details";
  byId("search-workspace").hidden = !["image","text","gallery"].includes(view);
  byId("library-heading").hidden = view !== "gallery";
  byId("drop-zone").hidden = view === "gallery";
  byId("search-subnav").hidden = view === "gallery";
  document.querySelectorAll("[data-mode]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.mode === view)));
  byId("file-workspace").hidden = view !== "files";
  state.searchRequest?.abort();
  state.revision++;
  if (view === "home") { loadMarket(); return; }
  if (view === "ai") { loadAiAssets(); return; }
  if (view === "details") { loadDetails(); return; }
  if (view === "files") {
    document.dispatchEvent(new Event("manager:open"));
    return;
  }
  const text = view === "text";
  label("search-title", text ? "自然语言搜索" : "以图搜图");
  label("search-subtitle", text ? "描述颜色、物件或场景，从图库中找相关画面。" : "上传参考图，在当前图库中查找相似素材。");
  byId("image-tools").hidden = text;
  byId("text-tools").hidden = !text;
  resetReference();
  feedback("text-feedback", "");
  showGallery(1);
}

async function searchText(event) {
  event?.preventDefault();
  const query = byId("text-query").value.trim();
  if (!query) {
    feedback("text-feedback", "请先填写要查找的画面。", true);
    return;
  }
  state.searchRequest?.abort();
  const controller = new AbortController();
  state.searchRequest = controller;
  const revision = ++state.revision;
  state.mode = "search";
  feedback("text-feedback", "正在查找相关画面…");
  results.setAttribute("aria-busy", "true");
  try {
    const payload = await api("/api/search/text", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({query, ...searchFilters()}), signal: controller.signal
    });
    if (revision !== state.revision || state.view !== "text") return;
    feedback("text-feedback", "");
    render(payload, true, true);
  } catch (error) {
    if (revision !== state.revision || error.name === "AbortError") return;
    feedback("text-feedback", error.message, true);
    showGallery(state.page);
  } finally {
    if (state.searchRequest === controller) state.searchRequest = null;
  }
}

for (const button of document.querySelectorAll("[data-view]")) {
  button.addEventListener("click", () => openView(button.dataset.view));
}
byId("text-search").addEventListener("submit", searchText);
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
byId("search-filters").addEventListener("submit", event => {
  event.preventDefault();
  if (state.mode === "gallery") showGallery(1);
  else if (state.view === "text") searchText();
  else if (state.image) search(state.image, state.crop);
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
byId("show-gallery").addEventListener("click", () => {
  resetReference();
  feedback("text-feedback", "");
  showGallery(state.page);
});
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
  }, delay ?? (document.hidden ? 25000 : state.running || !state.connected ||
    (state.view === "text" && state.semantic?.state === "indexing") ? 2000 : 12000));
}

document.addEventListener("visibilitychange", () => schedulePoll(document.hidden ? 25000 : 0));
schedulePoll(0);
