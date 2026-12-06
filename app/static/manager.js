"use strict";

const files = {csrf: null, writable: false, folder: ".", page: 1, pages: 1, items: [],
  chunkSize: 4 * 1024 ** 2, exportBody: null, exportId: null, exportActive: false, selected: new Set(), busy: false, ticket: 0, limit: 40, operation: null};

function fileHeaders() {
  return {"Content-Type": "application/json", "X-NAS-CSRF": files.csrf || ""};
}

function filePost(route, data) {
  return api("/api/files" + route, {method: "POST", headers: fileHeaders(), body: JSON.stringify(data)});
}

function fileControls() {
  const count = files.selected.size;
  label("file-selected", "已选 " + count + " 个");
  for (const id of ["file-download", "file-convert"]) byId(id).disabled = files.busy || files.exportActive || count === 0;
  for (const button of document.querySelectorAll("[data-write]")) {
    button.disabled = files.busy || !files.writable;
  }
  byId("file-move").disabled ||= count === 0;
  byId("file-rename").disabled ||= count !== 1;
  byId("file-parent").disabled = files.busy || files.folder === ".";
  byId("file-prev").disabled = files.busy || files.page <= 1;
  byId("file-next").disabled = files.busy || files.page >= files.pages;
  const visible = files.items.filter(item => !item.folder);
  byId("file-all").disabled = files.busy || visible.length === 0;
  byId("file-all").checked = visible.length > 0 && visible.every(item => files.selected.has(item.path));
  byId("file-all").indeterminate = count > 0 && !byId("file-all").checked;
}

function formatSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 ** 2) return (bytes / 1024).toFixed(1) + " KiB";
  return (bytes / (1024 ** 2)).toFixed(1) + " MiB";
}

const previewQueue = [];
let previewRequests = 0;
const previewObserver = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (entry.isIntersecting) {
      previewObserver.unobserve(entry.target);
      previewQueue.push(entry.target);
    }
  }
  drainFilePreviews();
}, {rootMargin:"120px"});

async function loadFilePreview(img) {
  let url = img.dataset.url;
  while (img.isConnected && img.offsetParent !== null) {
    const response = await fetch(url);
    if (response.status === 503) {
      await new Promise(resolve => setTimeout(resolve, 800 + Math.random() * 600));
      continue;
    }
    if (!response.ok && url !== img.dataset.fallback) {
      url = img.dataset.fallback;
      continue;
    }
    if (!response.ok) throw new Error("预览不可用");
    const blob = URL.createObjectURL(await response.blob());
    try {
      if (!img.isConnected) return;
      img.src = blob;
      await img.decode();
    } finally { URL.revokeObjectURL(blob); }
    return;
  }
}
function drainFilePreviews() {
  while (previewQueue.length && previewRequests < 2) {
    const img = previewQueue.shift();
    if (!img.isConnected) continue;
    previewRequests++;
    loadFilePreview(img).catch(() => { img.removeAttribute("src"); img.title = "预览不可用"; })
      .finally(() => { previewRequests--; drainFilePreviews(); });
  }
}

function fileRow(item) {
  const row = element("tr", "file-row");
  const selection = element("td");
  const name = element("td", "managed-name");
  const size = element("td", "managed-size", item.folder ? "—" : formatSize(item.size));
  const action = element("td", "managed-action");
  if (item.folder) {
    const link = element("button", "text-button folder-link", item.name + " /");
    link.type = "button";
    link.addEventListener("click", () => { if (!files.busy) listFiles(item.path); });
    name.append(link);
  } else {
    const checkbox = element("input");
    checkbox.type = "checkbox";
    checkbox.checked = files.selected.has(item.path);
    checkbox.setAttribute("aria-label", "选择 " + item.name);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked && files.selected.size >= files.limit) {
        checkbox.checked = false;
        feedback("file-notice", "每次最多选择 " + files.limit + " 个文件。", true);
      } else if (checkbox.checked) files.selected.add(item.path);
      else files.selected.delete(item.path);
      fileControls();
    });
    selection.append(checkbox);
    const title = element("span", "managed-filename", item.name);
    title.title = item.name;
    name.append(title);
    const link = element("a", "text-button", "原件");
    link.href = "/api/files/download?path=" + encodeURIComponent(item.path);
    link.setAttribute("download", item.name);
    link.setAttribute("aria-label", "下载 " + item.name);
    action.append(link);
  }
  if (!item.folder || byId("file-layout").value === "icons") {
    const icon = element("span", item.folder ? "file-glyph folder-glyph" : "file-glyph",
      item.folder ? "文件夹" : item.name.split(".").pop().toUpperCase());
    if (item.preview_url) {
      const preview = element("img");
      preview.dataset.fallback = item.preview_url;
      preview.alt = "";
      preview.dataset.url = item.thumbnail || item.preview_url;
      previewObserver.observe(preview);
      icon.append(preview);
    }
    if (item.folder) name.firstChild.prepend(icon);
    else name.prepend(icon);
  }
  row.append(selection, name, size, action);
  return row;
}

const fileLayout = byId("file-layout");
fileLayout.value = readTransfer("nas-file-layout") === "icons" ? "icons" : "list";
fileLayout.onchange = () => {
  saveTransfer("nas-file-layout", fileLayout.value);
  renderFiles();
};

function renderFiles() {
  previewObserver.disconnect();
  previewQueue.length = 0;
  byId("file-entries").dataset.layout = fileLayout.value;
  byId("file-rows").replaceChildren(...files.items.map(fileRow));
  if (!files.items.length) {
    const row = element("tr");
    const cell = element("td", "file-empty", "此目录暂无支持的图片文件。");
    cell.colSpan = 4;
    row.append(cell);
    byId("file-rows").append(row);
  }
  label("file-path", files.folder === "." ? "图库根目录" : files.folder);
  byId("file-pager").hidden = files.pages <= 1;
  label("file-page", files.page + " / " + files.pages);
  fileControls();
}

async function listFiles(folder = files.folder, page = 1) {
  const ticket = ++files.ticket;
  try {
    const data = await api("/api/files?folder=" + encodeURIComponent(folder) + "&page=" + page);
    if (ticket !== files.ticket) return;
    if (page > data.pages) return listFiles(folder, data.pages);
    files.folder = data.folder;
    files.page = data.page;
    files.pages = data.pages;
    files.items = data.items;
    files.selected.clear();
    renderFiles();
  } catch (error) {
    if (ticket === files.ticket) feedback("file-notice", error.message, true);
  }
}

async function configureFiles(sessionInfo) {
  files.csrf = sessionInfo.csrf;
  files.writable = sessionInfo.writable;
  files.limit = sessionInfo.max_selection;
  files.chunkSize = sessionInfo.chunk_size || files.chunkSize;
  byId("file-browser").hidden = !files.csrf;
  if (files.csrf) {
    feedback("file-notice", files.writable ? "" : "当前为只读管理，可下载和转换格式。");
    await listFiles();
    const saved = readTransfer("nas-last-export");
    if (!files.exportId && saved && /^[a-f0-9]{32}$/.test(saved.id)) {
      files.exportBody = saved.body;
      watchExport(saved.id);
    }
  }
}

document.addEventListener("manager:open", async () => {
  try {
    await configureFiles(await api("/api/files/session"));
  } catch (error) {
    feedback("file-notice", error.message, true);
  }
});

byId("file-all").addEventListener("change", event => {
  files.selected.clear();
  if (event.target.checked) {
    for (const item of files.items.filter(item => !item.folder).slice(0, files.limit)) files.selected.add(item.path);
  }
  renderFiles();
});
byId("file-parent").addEventListener("click", () => listFiles(files.folder.split("/").slice(0, -1).join("/") || "."));
byId("file-prev").addEventListener("click", () => listFiles(files.folder, files.page - 1));
byId("file-next").addEventListener("click", () => listFiles(files.folder, files.page + 1));
byId("file-upload").addEventListener("click", () => byId("file-input").click());

async function task(action) {
  if (files.busy) return;
  files.busy = true;
  fileControls();
  try { await action(); }
  catch (error) { feedback("file-notice", error.message, true); }
  finally {
    files.busy = false;
    fileControls();
  }
}

byId("file-input").addEventListener("change", event => {
  const pending = Array.from(event.target.files);
  event.target.value = "";
  if (!pending.length) return;
  task(async () => {
    let count = 0;
    const errors = [];
    for (const [index, file] of pending.entries()) {
      feedback("file-notice", "正在上传 " + (index + 1) + " / " + pending.length + " · " + file.name);

      try {
        await uploadFile(file, index + 1, pending.length);
        count++;
      } catch (error) { errors.push(file.name + " · " + error.message); }
    }
    await listFiles();
    feedback("file-notice", "已上传 " + count + " 个" + (errors.length ? "，失败 " + errors.length + " 个。 " + errors.slice(0, 3).join("；") : "。"), errors.length > 0);
  });
});

function readTransfer(key) {
  try { return JSON.parse(localStorage.getItem(key)); }
  catch { return null; }
}

function saveTransfer(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(value));
  } catch { /* Work without persistence when browser storage is unavailable. */ }
}

async function uploadFile(file, index, count) {
  const key = "nas-upload:" + JSON.stringify([files.folder, file.name, file.size, file.lastModified]);
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const resume = readTransfer(key) || Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  saveTransfer(key, resume);
  const start = () => filePost("/uploads", {folder: files.folder, name: file.name, size: file.size, resume});
  let state = await start();
  let retries = 0;
  while (!state.complete) {
    const percent = Math.floor(100 * state.offset / file.size);
    feedback("file-notice", "上传 " + index + " / " + count + " · " + file.name + " · " + percent + "%");
    try {
      state = await api("/api/files/uploads/" + resume, {method: "POST", headers: {
        "Content-Type": "application/octet-stream", "X-NAS-CSRF": files.csrf, "X-Upload-Offset": String(state.offset)
      }, body: file.slice(state.offset, state.offset + files.chunkSize)});
      retries = 0;
    } catch (error) {
      if (!(error instanceof TypeError) && error.status !== 409) throw error;
      if (retries++ >= 3) throw error;
      await new Promise(resolve => setTimeout(resolve, 700 * retries));
      state = await start();
    }
  }
  saveTransfer(key, null);
}


function exportSelection(convert) {
  const chosen = convert ? byId("file-format").value : null;
  startExport({paths: Array.from(files.selected), format: chosen, side: Number(byId("file-side").value)});
}

async function startExport(body) {
  if (files.exportActive) return;
  files.exportActive = true;
  fileControls();
  try {
    const data = await filePost("/exports", body);
    files.exportBody = body;
    saveTransfer("nas-last-export", {id: data.id, body});
    await watchExport(data.id);
  } catch (error) {
    feedback("file-notice", error.message, true);
  } finally {
    files.exportActive = false;
    fileControls();
  }
}

async function watchExport(id) {
  files.exportId = id;
  files.exportActive = true;
  fileControls();
  byId("export-panel").hidden = false;
  byId("export-link").hidden = true;
  byId("export-retry").hidden = true;
  byId("export-errors").hidden = true;
  let failures = [];
  try {
    while (files.csrf && files.exportId === id) {
      const job = await api("/api/files/exports/" + id);
      if (!files.csrf || files.exportId !== id) return;
      const progress = byId("export-progress");
      progress.max = job.total;
      progress.value = job.done;
      failures = job.failures.map(file => file.path);
      byId("export-error-list").replaceChildren(...job.failures.map(file =>
        element("li", "", file.path + " · " + file.error)));
      byId("export-errors").hidden = failures.length === 0;
      label("export-status", job.state === "running" ? "正在处理 " + job.done + " / " + job.total
        : job.state === "ready" ? "导出已完成 · " + (job.done - failures.length) + " 个文件可下载"
        : job.error || "导出失败");
      if (job.state === "running") {
        await new Promise(resolve => setTimeout(resolve, 1250));
        continue;
      }
      const download = byId("export-link");
      download.href = "/api/files/exports/" + id + "/download";
      download.download = job.name;
      download.hidden = job.state !== "ready";
      const retry = byId("export-retry");
      retry.hidden = failures.length === 0 || !files.exportBody;
      retry.onclick = () => startExport({...files.exportBody, paths: failures});
      return;
    }
  } catch (error) {
    if (files.csrf && files.exportId === id) label("export-status", error.message);
    files.exportId = null;
  } finally {
    files.exportActive = false;
    fileControls();
  }
}

byId("file-download").addEventListener("click", () => exportSelection(false));
byId("file-convert").addEventListener("click", () => exportSelection(true));

function openFileDialog(title, hint, value, operation) {
  files.operation = operation;
  byId("move-conflicts").hidden = true;
  byId("move-conflicts").replaceChildren();
  label("file-dialog-title", title);
  label("file-action-label", hint);
  feedback("file-action-error", "");
  byId("file-action-value").value = value;
  byId("file-dialog").showModal();
  byId("file-action-value").select();
}

byId("file-mkdir").addEventListener("click", () => openFileDialog("新建文件夹", "文件夹名称", "", async name => {
  await filePost("/folders", {folder: files.folder, name});
  await listFiles();
  feedback("file-notice", "已创建文件夹。");
}));

async function moveFiles(folder, name) {
  const payload = {paths: Array.from(files.selected), folder, name};
  const plan = await filePost("/move", {...payload, preview: true});
  const confirmed = byId("move-conflicts");
  const signature = JSON.stringify(plan.conflicts);
  if (plan.conflicts.length && (confirmed.hidden || confirmed.dataset.signature !== signature)) {
    confirmed.replaceChildren(...plan.conflicts.map(item => element("li", "", item.path + " → " + item.target)));
    confirmed.dataset.signature = signature;
    confirmed.hidden = false;
    throw new Error("这些目标路径已有同名文件，再点确认将尝试移动其余文件。");
  }
  const response = await filePost("/move", payload);
  const failed = response.items.filter(item => !item.ok);
  if (failed.length === response.items.length) throw new Error(failed[0].error);
  await listFiles();
  feedback("file-notice", "已处理 " + (response.items.length - failed.length) + " 个文件" +
    (failed.length ? "，部分失败 · " + failed[0].error : "。"), failed.length > 0);
}

byId("file-move").addEventListener("click", () => openFileDialog(
  "移动所选文件", "目标相对路径（. 表示图库根目录）", ".", folder => moveFiles(folder)));
byId("file-rename").addEventListener("click", () => {
  const path = Array.from(files.selected)[0];
  if (!path) return;
  openFileDialog("重命名文件", "新文件名（保留原扩展名）", path.split("/").at(-1),
    name => moveFiles(files.folder, name));
});
byId("file-action-cancel").addEventListener("click", () => byId("file-dialog").close());
byId("file-action").addEventListener("submit", async event => {
  event.preventDefault();
  const submit = byId("file-action-confirm");
  submit.disabled = true;
  try {
    await files.operation(byId("file-action-value").value.trim());
    byId("file-dialog").close();
  } catch (error) { feedback("file-action-error", error.message, true); }
  finally { submit.disabled = false; }
});
