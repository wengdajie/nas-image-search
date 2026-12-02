"use strict";

const files = {csrf: null, writable: false, folder: ".", page: 1, pages: 1, items: [],
  selected: new Set(), busy: false, ticket: 0, limit: 40, operation: null};

function fileHeaders() {
  return {"Content-Type": "application/json", "X-NAS-CSRF": files.csrf || ""};
}

function filePost(route, data) {
  return api("/api/files" + route, {method: "POST", headers: fileHeaders(), body: JSON.stringify(data)});
}

function fileControls() {
  const count = files.selected.size;
  label("file-selected", "已选 " + count + " 个");
  for (const id of ["file-download", "file-convert"]) byId(id).disabled = files.busy || count === 0;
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
  row.append(selection, name, size, action);
  return row;
}

function renderFiles() {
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
  byId("file-browser").hidden = !files.csrf;
  byId("file-locked").hidden = Boolean(files.csrf);
  byId("file-logout").hidden = !files.csrf;
  byId("file-login").hidden = !sessionInfo.enabled;
  label("file-config", sessionInfo.enabled ? "登录后可管理当前图库的文件。" :
    "请在 Docker 项目中设置至少 12 字符的 NAS_FILE_MANAGER_PASSWORD。开启上传和移动还需设置 NAS_LIBRARY_READ_ONLY=false。");
  if (files.csrf) {
    feedback("file-notice", files.writable ? "" : "当前为只读管理，可下载和转换格式。");
    await listFiles();
  }
}

document.addEventListener("manager:open", async () => {
  try {
    await configureFiles(await api("/api/files/session"));
  } catch (error) {
    feedback("file-notice", error.message, true);
  }
});

byId("file-login").addEventListener("submit", async event => {
  event.preventDefault();
  const field = byId("file-password");
  try {
    await configureFiles(await filePost("/session", {password: field.value}));
  } catch (error) {
    feedback("file-notice", error.message, true);
  } finally {
    field.value = "";
  }
});

byId("file-logout").addEventListener("click", async () => {
  if (files.busy) return;
  try {
    await filePost("/logout", {});
    feedback("file-notice", "");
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
      const form = new FormData();
      form.set("folder", files.folder);
      form.set("image", file);
      try {
        await api("/api/files/upload", {method: "POST", headers: {"X-NAS-CSRF": files.csrf}, body: form});
        count++;
      } catch (error) { errors.push(file.name + " · " + error.message); }
    }
    await listFiles();
    feedback("file-notice", "已上传 " + count + " 个" + (errors.length ? "，失败 " + errors.length + " 个。 " + errors.slice(0, 3).join("；") : "。"), errors.length > 0);
  });
});

function exportSelection(convert) {
  return task(async () => {
    const chosen = convert ? byId("file-format").value : null;
    feedback("file-notice", convert ? "正在转换并打包…" : "正在打包原件…");
    const body = {paths: Array.from(files.selected), format: chosen, side: Number(byId("file-side").value)};
    const response = await fetch("/api/files/export", {method: "POST", headers: fileHeaders(), body: JSON.stringify(body)});
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || "导出失败");
    }
    const url = URL.createObjectURL(await response.blob());
    const link = element("a");
    link.href = url;
    link.download = "gallery-" + (chosen || "originals") + ".zip";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    feedback("file-notice", "下载已开始。");
  });
}

byId("file-download").addEventListener("click", () => exportSelection(false));
byId("file-convert").addEventListener("click", () => exportSelection(true));

function openFileDialog(title, hint, value, operation) {
  files.operation = operation;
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
  const response = await filePost("/move", {paths: Array.from(files.selected), folder, name});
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
