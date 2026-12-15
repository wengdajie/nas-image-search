"use strict";

const catalogState = {categories: [], templates: [], csrf: null, edit: null, sizeEdit: null,
  selected: null, art: null, preview: 0, loaded: false, active: "sizes", ticket: 0, returnView: "gallery"};

async function refreshCatalog() {
  const data = await api("/api/catalog");
  catalogState.loaded = true;
  catalogState.categories = data.categories;
  catalogState.templates = data.templates;
  const groups = [...new Set(data.templates.map(item => item.product_group).filter(Boolean))];
  byId("mockup-group-names").replaceChildren(...groups.map(name => new Option(name, name)));
  const select = byId("search-size");
  const current = select.value;
  select.replaceChildren(new Option("全部尺寸", ""), ...data.categories.map(category =>
    new Option(category.name + " · " + category.sizes.length + " 组", category.id)));
  if (data.categories.some(category => String(category.id) === current)) select.value = current;
  if (state.galleryFilters.category && !data.categories.some(category => String(category.id) === state.galleryFilters.category)) {
    delete state.galleryFilters.category;
  }
  if (state.view === "settings") renderCatalog();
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
  if (catalogState.active === "sizes") byId("size-list").replaceChildren(...catalogState.categories.map(item => {
    const li = element("li");
    const sizes = item.sizes.map(size => size.width + "×" + size.height).join("、");
    li.append(element("span", "", item.name + " · " + sizes + " px"),
      catalogButton("编辑", () => setSizeEdit(item)), removeCatalogItem("/sizes/" + item.id, item.name));
    return li;
  }));
  if (catalogState.active === "mockups") byId("template-list").replaceChildren(...catalogState.templates.map(item => {
    const li = element("li");
    const thumb = element("img", "template-thumb");
    thumb.src = templateUrl(item.id);
    thumb.loading = "lazy";
    thumb.alt = "";
    li.append(thumb, element("span", "", (item.product_group ? item.product_group + " / " : "") + item.name + (item.layered ? "" : " · 旧模板")),
      catalogButton("编辑", () => setTemplateEdit(item)), removeCatalogItem("/templates/" + item.id, item.name));
    return li;
  }));
}

const sizeForm = byId("size-form");
const templateForm = byId("template-form");

function rowInput(row, labelText, name, config) {
  const labelNode = element("label", "", labelText);
  const input = element("input");
  Object.assign(input, {name}, config);
  labelNode.append(input);
  row.append(labelNode);
  return input;
}

function addSizeRow(size = {}) {
  const rows = byId("size-rows");
  if (rows.children.length >= 100) return;
  const row = element("div", "catalog-option-row");
  for (const [key, text] of [["width", "宽度 px"], ["height", "高度 px"]]) {
    rowInput(row, text, key, {type:"number", min:1, max:100000, required:true, value:size[key] || ""});
  }
  row.append(catalogButton("移除", () => {
    if (rows.children.length > 1) row.remove();
  }));
  rows.append(row);
}

function setSizeEdit(item = null) {
  catalogState.sizeEdit = item;
  sizeForm.reset();
  byId("size-rows").replaceChildren();
  (item?.sizes || [{}]).forEach(addSizeRow);
  sizeForm.elements.name.value = item?.name || "";
  byId("size-cancel").hidden = !item;
  label("size-save", item ? "保存分类" : "新增分类");
  if (item) sizeForm.elements.name.focus();
}

function addTemplateRow(item = null) {
  const rows = byId("template-rows");
  if (rows.children.length >= 8) return;
  const row = element("div", "catalog-option-row template-option-row");
  const name = rowInput(row, "颜色或款式名称", item ? "name" : "names", {maxLength:60, required:Boolean(item), value:item?.name || ""});
  rowInput(row, "底图", "backgrounds", {type:"file", accept:".png,.jpg,.jpeg,.webp", required:!item});
  rowInput(row, "透明蒙版", "masks", {type:"file", accept:".png,.webp", required:!item});
  if (!item) row.append(catalogButton("移除", () => {
    if (rows.children.length > 1) row.remove();
  }));
  rows.append(row);
  if (item) name.focus();
}

function setTemplateEdit(item = null) {
  catalogState.edit = item;
  templateForm.elements.product_group.value = item?.product_group || "";
  byId("template-rows").replaceChildren();
  addTemplateRow(item);
  byId("template-add").hidden = Boolean(item);
  byId("template-cancel").hidden = !item;
  label("template-save", item ? "保存修改" : "保存样机");
}

async function selectSettings(section) {
  catalogState.active = section;
  const ticket = ++catalogState.ticket;
  for (const panel of document.querySelectorAll("[data-settings-panel]")) panel.hidden = panel.dataset.settingsPanel !== section;
  for (const button of document.querySelectorAll("[data-setting]")) button.setAttribute("aria-pressed", String(button.dataset.setting === section));
  feedback("catalog-feedback", "");
  if (["sizes","mockups"].includes(section) && catalogState.loaded) renderCatalog();
  else feedback("catalog-feedback", "正在读取当前设置…");
  try {
    if (section === "webhooks") await loadWebhooks();
    else if (section === "users") await loadMembers();
    else if (section === "ai") await loadAiSettings();
    else await (section === "trends" ? loadMarketSettings() : refreshCatalog());
    if (catalogState.ticket === ticket) feedback("catalog-feedback", "");
  } catch (error) {
    if (catalogState.ticket === ticket) feedback("catalog-feedback", error.message, true);
  }
}

function openSettings() {
  catalogState.csrf = workspaceAccount.csrf;
  selectSettings(catalogState.active);
}

byId("catalog-open").onclick = () => {
  if (state.view === "settings") return;
  catalogState.returnView = state.view;
  openView("settings");
};
byId("catalog-close").onclick = () => openView(catalogState.returnView);
for (const button of document.querySelectorAll("[data-setting]")) button.onclick = () => selectSettings(button.dataset.setting);
byId("size-add").onclick = () => addSizeRow();
byId("size-cancel").onclick = () => setSizeEdit();
byId("template-add").onclick = () => addTemplateRow();
byId("template-cancel").onclick = () => setTemplateEdit();
setSizeEdit();
setTemplateEdit();

catalogAction(sizeForm, async data => {
  const heights = data.getAll("height");
  const sizes = data.getAll("width").map((width, index) =>
    ({width:Number(width), height:Number(heights[index])}));
  const editing = catalogState.sizeEdit;
  await catalogWrite(editing ? "/sizes/" + editing.id : "/sizes", "POST", {name:data.get("name"), sizes});
  setSizeEdit();
  await refreshCatalog();
  if (state.view === "gallery") showGallery(1);
  feedback("catalog-feedback", "尺寸分类已保存。");
});
catalogAction(templateForm, async data => {
  const editing = catalogState.edit;
  await catalogWrite(editing ? "/templates/" + editing.id : "/templates", "POST", data);
  setTemplateEdit();
  await refreshCatalog();
  feedback("catalog-feedback", "样机模板已保存。");
});

const templateUrl = id => "/api/catalog/templates/" + id + "/image";
async function loadBitmap(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("图片暂时无法预览。");
  return createImageBitmap(await response.blob());
}

function drawMockup(canvas, template, art, options, mask) {
  const width = canvas.width = template.width;
  const height = canvas.height = template.height;
  const ctx = canvas.getContext("2d");
  if (mask) {
    // The 500 × 800 shell uses one print frame across every lens and color.
    // Nonstandard legacy canvases keep their original full-bleed placement.
    const fixed = width * 8 === height * 5;
    const x = fixed ? 77 * width / 500 : 0;
    const y = fixed ? 35 * height / 800 : 0;
    const w = fixed ? 349 * width / 500 : width;
    const h = fixed ? 733 * height / 800 : height;
    const scale = Math.max(w / art.width, h / art.height);
    const artWidth = art.width * scale, artHeight = art.height * scale;
    ctx.drawImage(template, 0, 0);
    ctx.save();
    ctx.beginPath();
    ctx.rect(x,y,w,h);
    ctx.clip();
    ctx.drawImage(art, x + (w - artWidth) / 2, y + (h - artHeight) / 2, artWidth, artHeight);
    ctx.restore();
    ctx.drawImage(mask, 0, 0);
    return;
  }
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
    const overlay = item.layered ? loadBitmap("/api/catalog/templates/" + item.id + "/mask") : null;
    Promise.allSettled([art, loadBitmap(templateUrl(item.id)), overlay]).then(([pattern, base, mask]) => {
      try {
        if (!cell.isConnected) return;
        const error = [pattern, base, mask].find(result => result.status === "rejected");
        if (error) {
          status.textContent = error.reason.message;
          return;
        }
        drawMockup(canvas, base.value, pattern.value, item, mask.value);
        canvas.hidden = false;
        status.hidden = true;
      } finally {
        base.value?.close();
        mask.value?.close();
      }
    });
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
    const groups = new Map();
    for (const template of catalogState.templates) {
      const key = template.product_group ? "group:" + template.product_group : "template:" + template.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(template);
    }
    const available = [...groups.keys()];
    catalogState.selected = new Set();
    const identity = item.thumbnail.split("/").pop();

    const label = element("label", "mockup-option", "产品组");
    const select = element("select");
    const prompt = new Option("请选择产品", "", true, true);
    prompt.disabled = true;
    select.add(prompt);
    for (const [key, variants] of groups) {
      const name = variants[0].product_group || variants[0].name;
      select.add(new Option(name + " · " + variants.length + " 款", String(available.indexOf(key))));
    }

    label.append(select);
    const choices = element("div", "mockup-select");
    function chooseGroup() {
      const variants = groups.get(available[Number(select.value)]);
      catalogState.art ??= loadBitmap("/api/catalog/art/" + identity);
      catalogState.art.catch(() => {});
      catalogState.selected = new Set(variants.map(variant => variant.id));
      choices.replaceChildren(...variants.map(variant => {
        const field = element("label", "mockup-option");
        const input = element("input");
        input.type = "checkbox";
        input.checked = catalogState.selected.has(variant.id);
        input.onchange = () => {
          if (input.checked) catalogState.selected.add(variant.id);
          else catalogState.selected.delete(variant.id);
          renderMockups();
        };
        field.append(input, variant.name);
        return field;
      }));
      renderMockups();
    }
    select.onchange = chooseGroup;
    byId("mockup-select").replaceChildren(label, choices);
    feedback("mockup-feedback", "请选择要预览的产品。");
  } catch (error) { feedback("mockup-feedback", error.message, true); }
}
byId("mockup-close").addEventListener("click", () => byId("mockup-dialog").close());
byId("mockup-dialog").addEventListener("close", () => {
  catalogState.preview++;
  byId("mockup-grid").replaceChildren();
  catalogState.art?.then(bitmap => bitmap.close()).catch(() => {});
  catalogState.art = null;
});
