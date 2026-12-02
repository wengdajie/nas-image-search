"use strict";

const byId = id => document.getElementById(id);
const results = document.querySelector(".results");
const state = {
  folder: null, page: 1, mode: "gallery", revision: 0, statusRequest: 0,
  signature: "", scanMessage: "", loadingFolder: false, running: false, connected: false
};

async function api(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw new Error(payload.error || "请求失败，请稍后重试");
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

function displayFolder(folder) {
  return folder === "." ? "共享根目录" : folder;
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

function makeCard(item, folder) {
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
  meta.append(element("span", "", item.format));
  if (item.score !== undefined) {
    const score = element("span", "score", item.score.toFixed(1) + "%");
    score.setAttribute("aria-label", "相似度 " + score.textContent);
    meta.append(score);
  }
  const name = element("p", "file-name", item.name);
  name.title = path;
  const footer = element("div", "card-footer");
  const dir = element("span", "file-dir", path.slice(0, path.lastIndexOf("/") + 1) || "根目录");
  dir.title = path;
  const copy = element("button", "text-button copy", "复制路径");
  copy.type = "button";
  copy.setAttribute("aria-label", "复制 " + item.name + " 的路径");
  copy.addEventListener("click", () => copyPath(path));
  footer.append(dir, copy);
  body.append(meta, name, footer);
  card.append(figure, body);
  return card;
}

function render(payload, search) {
  label("results-title", search ? "相似素材" : "图库");
  label("results-summary", displayFolder(payload.folder) + " · " +
    (search ? payload.items.length + " 个结果，按相似度排序" : payload.total + " 个素材"));
  byId("show-gallery").hidden = !search;
  byId("grid").replaceChildren(...payload.items.map(item => makeCard(item, payload.folder)));
  byId("empty").hidden = payload.items.length !== 0;
  label("empty", search ? "当前文件夹还没有可搜索的图片。" :
    (state.running ? "正在建立索引，缩略图将在生成后显示。" : "当前文件夹还没有已索引的图片。"));
  byId("pager").hidden = search || payload.pages <= 1;
  byId("previous").disabled = payload.page <= 1;
  byId("next").disabled = payload.page >= payload.pages;
  if (!search) label("page-number", payload.page + " / " + payload.pages);
  results.setAttribute("aria-busy", "false");
}

async function showGallery(page = 1) {
  state.mode = "gallery";
  const revision = ++state.revision;
  try {
    const payload = await api("/api/gallery?page=" + page);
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
  byId("reference").hidden = true;
  byId("reference").removeAttribute("src");
  byId("upload-mark").hidden = false;
  label("reference-name", "拖入图片，或粘贴截图");
  feedback("search-feedback", "");
}

function scanControls() {
  byId("load-folder").disabled = !state.connected || state.loadingFolder;
  byId("rescan").disabled = byId("load-folder").disabled || state.running;
}

function applyStatus(value) {
  const changedFolder = value.folder !== state.folder;
  const signature = [value.folder, value.status, value.checked, value.updated, value.indexed].join("|");
  if (changedFolder) {
    state.folder = value.folder;
    state.mode = "gallery";
    state.page = 1;
    state.revision++;
    byId("folder").value = value.folder;
    byId("grid").replaceChildren();
    byId("pager").hidden = true;
    byId("empty").hidden = true;
    byId("show-gallery").hidden = true;
    label("results-title", "图库");
    label("results-summary", displayFolder(value.folder) + " · 正在载入素材");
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
  label("scan-details", statusText);
  byId("errors").hidden = value.failed === 0;
  label("errors", value.failed + " 个文件生成失败，查看详情");
  if (value.message || (state.scanMessage && byId("scan-feedback").textContent === state.scanMessage)) {
    feedback("scan-feedback", value.message, Boolean(value.message));
  }
  state.scanMessage = value.message;
  if (state.mode === "gallery" && signature !== state.signature) showGallery(state.page);
  state.signature = signature;
}

async function poll() {
  if (state.loadingFolder) return;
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

async function startScan(payload) {
  if (state.loadingFolder) return;
  state.loadingFolder = true;
  state.statusRequest++;
  scanControls();
  feedback("scan-feedback", "");
  try {
    const value = await api("/api/scan", { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    if (payload.folder !== undefined) byId("folder").value = value.folder;
    applyStatus(value);
  } catch (error) {
    feedback("scan-feedback", error.message, true);
  } finally {
    state.loadingFolder = false;
    scanControls();
  }
}

async function search(file) {
  if (!file) return;
  if (!state.connected) {
    feedback("search-feedback", "正在连接图库，请稍后重试", true);
    return;
  }
  if (file.size >= 32 * 1024 ** 2) {
    feedback("search-feedback", "参考图上传上限为 32 MB", true);
    return;
  }
  const revision = ++state.revision;
  state.mode = "search";
  byId("reference").hidden = true;
  byId("upload-mark").hidden = false;
  label("reference-name", file.name || "剪贴板图片");
  feedback("search-feedback", "正在查找相似素材…");
  results.setAttribute("aria-busy", "true");
  const form = new FormData();
  form.set("image", file, file.name || "clipboard.png");
  try {
    const payload = await api("/api/search", { method: "POST", body: form });
    if (revision !== state.revision) return;
    if (payload.folder !== state.folder) {
      feedback("search-feedback", "扫描范围已切换，请重新选择参考图", true);
      await poll();
      return;
    }
    byId("reference").src = payload.preview;
    byId("reference").hidden = false;
    byId("upload-mark").hidden = true;
    feedback("search-feedback", "");
    render(payload, true);
  } catch (error) {
    if (revision !== state.revision) return;
    feedback("search-feedback", error.message, true);
    showGallery(state.page);
  }
}

byId("folder-form").addEventListener("submit", event => {
  event.preventDefault();
  startScan({ folder: byId("folder").value });
});
byId("rescan").addEventListener("click", () => startScan({}));
byId("previous").addEventListener("click", () => showGallery(state.page - 1));
byId("next").addEventListener("click", () => showGallery(state.page + 1));
byId("show-gallery").addEventListener("click", () => {
  resetReference();
  showGallery(state.page);
});
byId("errors").addEventListener("click", async () => {
  try {
    const payload = await api("/api/errors");
    const folder = state.folder;
    const items = payload.items.map(item => {
      const li = element("li");
      li.append(element("strong", "", fullPath(folder, item.path)), document.createElement("br"), item.error);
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
  dropZone.classList.add("dragging");
});
dropZone.addEventListener("dragleave", event => {
  if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove("dragging");
});
dropZone.addEventListener("drop", event => {
  event.preventDefault();
  dropZone.classList.remove("dragging");
  search(event.dataTransfer.files[0]);
});

poll();
setInterval(poll, 2000);
