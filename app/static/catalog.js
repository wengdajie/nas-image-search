"use strict";

const catalogState = {categories: [], templates: [], csrf: null, edit: null,
  selected: null, art: null, preview: 0};

async function refreshCatalog() {
  const data = await api("/api/catalog");
  catalogState.categories = data.categories;
  catalogState.templates = data.templates;
  const select = byId("search-size");
  const current = select.value;
  select.replaceChildren(new Option("全部尺寸", ""), ...data.categories.map(category =>
    new Option(category.name + " · " + category.width + "×" + category.height, category.id)));
  if (data.categories.some(category => String(category.id) === current)) select.value = current;
  if (!byId("catalog-editor").hidden) renderCatalog();
}

async function catalogWrite(route, method, body) {
  const headers = {"X-NAS-CSRF": catalogState.csrf || ""};
  if (body && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  return api("/api/catalog" + route, {method, headers, body});
}

function catalogAction(form, action) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    feedback("catalog-feedback", "");
    try { await action(new FormData(form)); }
    catch (error) { feedback("catalog-feedback", error.message, true); }
    finally { button.disabled = false; }
  });
}

function catalogButton(text, action) {
  const button = element("button", "text-button", text);
  button.type = "button";
  button.addEventListener("click", action);
  return button;
}

function removeCatalogItem(route, name) {
  return catalogButton("移除", async () => {
    if (!window.confirm("移除「" + name + "」？")) return;
    try {
      await catalogWrite(route, "DELETE");
      await refreshCatalog();
      if (state.mode === "gallery") showGallery(1);
    } catch (error) { feedback("catalog-feedback", error.message, true); }
  });
}

function renderCatalog() {
  byId("size-list").replaceChildren(...catalogState.categories.map(item => {
    const li = element("li");
    li.append(element("span", "", item.name + " · " + item.width + " × " + item.height + " px"),
              removeCatalogItem("/sizes/" + item.id, item.name));
    return li;
  }));
  byId("template-list").replaceChildren(...catalogState.templates.map(item => {
    const li = element("li");
    const thumb = element("img", "template-thumb");
    thumb.src = templateUrl(item.id);
    thumb.loading = "lazy";
    thumb.alt = "";
    li.append(thumb, element("span", "", item.name),
      catalogButton("编辑", () => setTemplateEdit(item)), removeCatalogItem("/templates/" + item.id, item.name));
    return li;
  }));
}

const templateForm = byId("template-form");
function setTemplateEdit(item = null) {
  catalogState.edit = item;
  templateForm.reset();
  byId("template-files-label").hidden = Boolean(item);
  templateForm.elements.templates.required = !item;
  byId("template-name-label").hidden = !item;
  templateForm.elements.name.required = Boolean(item);
  byId("template-cancel").hidden = !item;
  label("template-save", item ? "保存模板" : "批量添加");
  if (item) {
    for (const key of ["name", "x", "y", "width", "height", "radius", "layer", "fit"]) {
      templateForm.elements.namedItem(key).value = item[key];
    }
    templateForm.elements.name.focus();
  }
}

function catalogSession(sessionInfo) {
  catalogState.csrf = sessionInfo.csrf;
  byId("catalog-login").hidden = !sessionInfo.enabled || Boolean(sessionInfo.csrf);
  byId("catalog-editor").hidden = !sessionInfo.csrf;
  feedback("catalog-feedback", !sessionInfo.enabled ? "请在 Docker 项目设置 NAS_FILE_MANAGER_PASSWORD 后启用设置。" : "");
  if (sessionInfo.csrf) renderCatalog();
}

byId("catalog-open").addEventListener("click", async () => {
  byId("catalog-dialog").showModal();
  byId("catalog-editor").hidden = true;
  byId("catalog-login").hidden = true;
  feedback("catalog-feedback", "正在加载设置…");
  try {
    const [sessionInfo] = await Promise.all([api("/api/files/session"), refreshCatalog()]);
    catalogSession(sessionInfo);
  } catch (error) { feedback("catalog-feedback", error.message, true); }
});
byId("catalog-close").addEventListener("click", () => byId("catalog-dialog").close());
byId("template-cancel").addEventListener("click", () => setTemplateEdit());
catalogAction(byId("catalog-login"), async () => {
  const field = byId("catalog-password");
  try {
    catalogSession(await api("/api/files/session", {method: "POST",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({password: field.value})}));
  } finally { field.value = ""; }
});
catalogAction(byId("size-form"), async data => {
  await catalogWrite("/sizes", "POST", {name: data.get("name"),
    width: Number(data.get("width")), height: Number(data.get("height"))});
  byId("size-form").reset();
  await refreshCatalog();
  feedback("catalog-feedback", "已添加尺寸分类。");
});
catalogAction(templateForm, async data => {
  const editing = catalogState.edit;
  if (!editing && templateForm.elements.templates.files.length > 8) {
    throw new Error("每次最多选择 8 张样机模板。");
  }
  if (editing) {
    data.delete("templates");
    await catalogWrite("/templates/" + editing.id, "POST", Object.fromEntries(data));
  } else await catalogWrite("/templates", "POST", data);
  setTemplateEdit();
  await refreshCatalog();
  feedback("catalog-feedback", editing ? "已保存模板。" : "已添加模板。");
});

const templateUrl = id => "/api/catalog/templates/" + id + "/image";
async function loadBitmap(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("图片暂时无法预览。");
  return createImageBitmap(await response.blob());
}

function drawMockup(canvas, template, art, options) {
  const width = canvas.width = template.width;
  const height = canvas.height = template.height;
  const ctx = canvas.getContext("2d");
  const x = width * options.x / 100;
  const y = height * options.y / 100;
  const printWidth = width * options.width / 100;
  const printHeight = height * options.height / 100;
  const radius = Math.min(printWidth, printHeight) * options.radius / 100;
  const scale = Math[options.fit === "cover" ? "max" : "min"](
    printWidth / art.width, printHeight / art.height);
  const artWidth = art.width * scale;
  const artHeight = art.height * scale;
  if (options.layer === "back") ctx.drawImage(template, 0, 0);
  ctx.save();
  ctx.beginPath();
  ctx.roundRect(x, y, printWidth, printHeight, radius);
  ctx.clip();
  ctx.drawImage(art, x + (printWidth - artWidth) / 2, y + (printHeight - artHeight) / 2, artWidth, artHeight);
  ctx.restore();
  if (options.layer === "front") ctx.drawImage(template, 0, 0);
}

function renderMockups() {
  const grid = byId("mockup-grid");
  const art = catalogState.art;
  const selected = catalogState.templates.filter(item => catalogState.selected.has(item.id));
  feedback("mockup-feedback", selected.length ? "" : "勾选一个或多个模板查看效果。");
  grid.replaceChildren(...selected.map(item => {
    const cell = element("li", "mockup-card");
    const canvas = element("canvas");
    canvas.hidden = true;
    canvas.setAttribute("aria-label", item.name + " 样机预览");
    const status = element("p", "feedback", "正在生成…");
    cell.append(element("strong", "", item.name), status, canvas);
    Promise.all([art, loadBitmap(templateUrl(item.id))]).then(([pattern, template]) => {
      try {
        if (!cell.isConnected) return;
        drawMockup(canvas, template, pattern, item);
        canvas.hidden = false;
        status.hidden = true;
      } finally { template.close(); }
    }).catch(error => { status.textContent = error.message; });
    return cell;
  }));
}

async function openMockups(item) {
  label("mockup-name", item.name);
  byId("mockup-select").replaceChildren();
  byId("mockup-grid").replaceChildren();
  feedback("mockup-feedback", "正在读取样机模板…");
  byId("mockup-dialog").showModal();
  const ticket = ++catalogState.preview;
  try {
    await refreshCatalog();
    if (ticket !== catalogState.preview) return;
    if (!catalogState.templates.length) {
      feedback("mockup-feedback", "请先在「设置」中添加样机模板。");
      return;
    }
    catalogState.selected ??= new Set(catalogState.templates.slice(0, 4).map(template => template.id));
    const identity = item.thumbnail.split("/").pop();
    catalogState.art = loadBitmap("/api/catalog/art/" + identity);
    catalogState.art.catch(() => {});
    byId("mockup-select").replaceChildren(...catalogState.templates.map(template => {
      const field = element("label", "mockup-option");
      const checkbox = element("input");
      checkbox.type = "checkbox";
      checkbox.checked = catalogState.selected.has(template.id);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) catalogState.selected.add(template.id);
        else catalogState.selected.delete(template.id);
        renderMockups();
      });
      field.append(checkbox, template.name);
      return field;
    }));
    renderMockups();
  } catch (error) { feedback("mockup-feedback", error.message, true); }
}
byId("mockup-close").addEventListener("click", () => byId("mockup-dialog").close());
byId("mockup-dialog").addEventListener("close", () => {
  catalogState.preview++;
  byId("mockup-grid").replaceChildren();
  catalogState.art?.then(bitmap => bitmap.close()).catch(() => {});
  catalogState.art = null;
});
refreshCatalog().catch(() => {});
