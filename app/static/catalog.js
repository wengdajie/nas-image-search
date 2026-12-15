"use strict";

const catalogState = {categories: [], templates: [], csrf: null, edit: null, sizeEdit: null,
  selected: null, art: null, preview: 0, loaded: false, active: "sizes", ticket: 0, returnView: "gallery"};

async function refreshCatalog() {
  const data = await api("/api/catalog");
  catalogState.loaded = true;
  catalogState.categories = data.categories;
  catalogState.templates = data.templates;
  catalogState.straps = data.straps || [];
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
  if (catalogState.active === "mockups") {
    const groups = new Map();
    for (const item of catalogState.templates) {
      const key = item.product_group || item.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    byId("template-list").replaceChildren(...Array.from(groups.values(), items => {
      const li = element("li");
      const area = items[0].print_area || {};
      const info = element("span");
      info.append(element("strong","", (items[0].product_group || items[0].name) + " · " + items.length + " 色"),
        element("small","", (area.width || 349) + " × " + (area.height || 733) + " px"));
      const colors = element("div","group-colors");
      for (const item of items) {
        const color = element("figure");
        color.append(catalogThumb(templateUrl(item.id)), element("figcaption","",item.name));
        colors.append(color);
      }
      info.append(colors);
      li.append(info, catalogButton("编辑整组", () => setTemplateEdit(items)));
      if (items.length === 1) li.append(removeCatalogItem("/templates/"+items[0].id,items[0].name));
      return li;
    }));
  }
  if (catalogState.active === "straps") byId("strap-list").replaceChildren(...catalogState.straps.map(item => {
    const li = element("li");
    li.append(catalogThumb(strapUrl(item)),element("span","",item.name + " · " + item.audience + (item.mode==="side" ? " · 并排对色" : " · 透明叠加")),
      catalogButton("编辑",()=>editStrap(item)),removeCatalogItem("/straps/"+item.id,item.name));
    return li;
  }));
}

function catalogThumb(url) {
  const image = element("img","template-thumb");
  image.src = url;
  image.loading = "lazy";
  image.alt = "";
  return image;
}

const strapForm = byId("strap-form");
const strapUrl = item => "/api/catalog/straps/"+item.id+"/image?v="+item.revision;
function editStrap(item) {
  strapForm.reset();
  strapForm.dataset.edit = item?.id || "";
  strapForm.elements.images.required = !item;
  strapForm.elements.images.multiple = !item;
  byId("strap-cancel").hidden = !item;
  strapForm.elements.namedItem("name").value = item?.name || "";
  strapForm.elements.audience.value = item?.audience || "中性";
  strapForm.elements.mode.value = item?.mode || "side";
  if (item) strapForm.elements.namedItem("name").focus();
}
byId("strap-cancel").onclick = () => editStrap();
catalogAction(strapForm,async data => {
  const id = strapForm.dataset.edit;
  await catalogWrite("/straps"+(id?"/"+id:""),"POST",data);
  editStrap();
  await refreshCatalog();
  feedback("catalog-feedback","挂绳配件已保存。");
});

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
  if (rows.children.length >= 40) return feedback("catalog-feedback","最多 40 个颜色。",true);
  const row = element("div","catalog-option-row template-option-row");
  row.dataset.id = item?.id || 0;
  if (item) row.append(catalogThumb(templateUrl(item.id)));
  else row.append(element("small","","新色"));
  rowInput(row, "颜色名称", "names", {maxLength:60, required:true, value:item?.name || ""});
  rowInput(row, item ? "替换底图" : "底图", "backgrounds", {type:"file", accept:".png,.jpg,.jpeg,.webp", required:!item});
  rowInput(row, item ? "替换蒙版" : "透明蒙版", "masks", {type:"file", accept:".png,.webp", required:!item});
  row.append(catalogButton("移除", () => {
    if (rows.children.length < 2) return feedback("catalog-feedback","组内至少保留一个颜色。",true);
    row.remove();
  }));
  rows.append(row);
}

const areaFields = ["width","height","x","y"];
function updateArea() {
  const [w,h,x,y] = areaFields.map((key,i) => {
    const value = templateForm.elements["print_"+key].value;
    return value ? Number(value) : [349,733][i];
  });
  const left = x ?? (500-w)/2, top = y ?? (800-h)/2;
  const frame = templateForm.querySelector(".area-sample i");
  frame.classList.toggle("outside",left+w>500 || top+h>800);
  Object.assign(frame.style,{width:w/5+"%",height:h/8+"%",left:left/5+"%",top:top/8+"%"});
}
templateForm.addEventListener("input", updateArea);
byId("area-default").onclick = () => {
  for (const key of areaFields) templateForm.elements["print_"+key].value = "";
  updateArea();
};
function setTemplateEdit(items = null) {
  catalogState.edit = items;
  const area = items?.[0].print_area || {};
  templateForm.elements.product_group.value = items?.[0].product_group || items?.[0].name || "";
  for (const key of areaFields) templateForm.elements["print_"+key].value = area[key] ?? "";
  templateForm.elements.print_fit.value = area.fit || "stretch";
  updateArea();
  byId("template-rows").replaceChildren();
  (items || [null]).forEach(addTemplateRow);
  byId("template-cancel").hidden = !items;
  label("template-save", items ? "保存整组" : "保存样机");
  if (items) templateForm.elements.product_group.focus();
}

const promptForm=byId("studio-prompts");
function fillStudioPrompts(values) {
  for (const key of ["product","score"]) promptForm.elements[key].value=values[key];
}
catalogAction(promptForm,async data=>{
  await adminChange("/api/admin/studio-prompts","POST",Object.fromEntries(data));
  feedback("catalog-feedback","主图和搭配评分提示词已保存。");
});
async function selectSettings(section) {
  catalogState.active = section;
  const ticket = ++catalogState.ticket;
  for (const panel of document.querySelectorAll("[data-settings-panel]")) panel.hidden = panel.dataset.settingsPanel !== section;
  for (const button of document.querySelectorAll("[data-setting]")) button.setAttribute("aria-pressed", String(button.dataset.setting === section));
  feedback("catalog-feedback", "");
  if (["sizes","mockups","straps"].includes(section) && catalogState.loaded) renderCatalog();
  else feedback("catalog-feedback", "正在读取当前设置…");
  try {
    if (section === "studio-prompts") {
      const config=await api("/api/admin/studio-prompts");
      if(ticket!==catalogState.ticket) return;
      fillStudioPrompts(config.values);
      byId("reset-prompts").onclick=()=>fillStudioPrompts(config.defaults);
    } else if (section === "webhooks") await loadWebhooks();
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
  const editing = catalogState.edit || [];
  data.set("original",editing[0]?.product_group || "");
  data.delete("backgrounds");
  data.delete("masks");
  const rows = [...byId("template-rows").children];
  const removed = editing.filter(item => !rows.some(row => Number(row.dataset.id) === item.id));
  if (removed.length && !confirm("保存时移除颜色「" + removed.map(item=>item.name).join("、")+"」？")) return;
  for (const item of removed) data.append("removed",item.id);
  for (const item of editing) data.append("versions",item.revision);
  rows.forEach((row,i)=>{
    data.append("ids",row.dataset.id);
    const [base,mask] = [...row.querySelectorAll("input[type=file]")].map(f=>f.files[0]);
    if (base) data.append("base"+i,base);
    if (mask) data.append("mask"+i,mask);
  });
  await catalogWrite("/template-groups","POST",data);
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
    const area = options.print_area || {};
    const w = (area.width ?? 349) * width / 500;
    const h = (area.height ?? 733) * height / 800;
    const x = area.x == null ? (width-w)/2 : area.x * width / 500;
    const y = area.y == null ? (height-h)/2 : area.y * height / 800;
    // Scale the entire source canvas, including transparent margins. Never trim alpha.
    const scale = (area.fit==="contain" ? Math.min : Math.max)(w/art.width,h/art.height);
    const stretch = !area.fit || area.fit==="stretch";
    const artWidth = stretch ? w : art.width*scale, artHeight = stretch ? h : art.height*scale;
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
