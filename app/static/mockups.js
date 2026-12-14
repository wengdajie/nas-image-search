"use strict";

const studio = {
  groups: new Map(), selected: new Set(), art: null, name: "", generation: 0,
  pending: false, zoom: 1, angle: 0, urls: [], setup: 0, reading: 0
};
const studioFile = byId("studio-file");
const studioBox = byId("studio-lightbox");

function studioControls() {
  const count = [...studio.selected].reduce((n, key) => n + studio.groups.get(key).items.length, 0);
  byId("studio-run").disabled = !studio.art || !count || studio.pending || !!studio.reading;
  label("studio-run", studio.reading ? "读取中…" : studio.pending ? "正在合成…" : count ? "合成 " + count + " 款" : "合成预览");
  label("studio-all", studio.selected.size && studio.selected.size === studio.groups.size ? "取消全选" : "全选");
  byId("studio-all").disabled = !studio.groups.size;
  for (const button of byId("studio-groups").children) {
    button.setAttribute("aria-pressed", String(studio.selected.has(button.value)));
  }
}

function clearStudioOutput() {
  studio.generation++;
  studio.pending = false;
  if (studioBox.open) studioBox.close();
  byId("studio-output").replaceChildren();
  for (const url of studio.urls) URL.revokeObjectURL(url);
  studio.urls = [];
  feedback("studio-status", !studio.groups.size ? "暂无可用样机，请管理员在设置中添加样机模板。" :
    !studio.art ? "请先上传图案，选择产品组后手动合成。" :
    !studio.selected.size ? "可选择多个产品组，同时预览各组配色。" : "已选 " + studio.selected.size + " 个产品组，点击合成预览。");
  studioControls();
}

async function openMockupStudio() {
  const setup = ++studio.setup;
  feedback("studio-status", "正在读取产品组…");
  byId("studio-run").disabled = true;
  try {
    await refreshCatalog();
    if (studio.setup !== setup) return;
    const groups = new Map();
    for (const item of catalogState.templates) {
      const key = item.product_group ? "group:" + item.product_group : "item:" + item.id;
      if (!groups.has(key)) groups.set(key, {name:item.product_group || item.name, items:[]});
      groups.get(key).items.push(item);
    }
    studio.groups = groups;
    studio.selected = new Set([...studio.selected].filter(key => groups.has(key)));
    byId("studio-groups").replaceChildren(...Array.from(groups, ([key, group]) => {
      const button = element("button", "", group.name + " · " + group.items.length + " 款");
      button.type = "button";
      button.value = key;
      button.onclick = () => {
        if (studio.selected.has(key)) studio.selected.delete(key);
        else studio.selected.add(key);
        clearStudioOutput();
      };
      return button;
    }));
    clearStudioOutput();
  } catch (error) { feedback("studio-status", error.message, true); }
}
byId("studio-all").onclick = () => {
  studio.selected = studio.selected.size === studio.groups.size ? new Set() : new Set(studio.groups.keys());
  clearStudioOutput();
};

async function studioUpload(file) {
  if (!file) return;
  if (!["image/png","image/jpeg","image/webp"].includes(file.type) || file.size > 32*1024**2) {
    feedback("studio-status", "请选择 32 MB 以内的 PNG、JPG 或 WebP。", true);
    return;
  }
  clearStudioOutput();
  const ticket = studio.reading = ++studio.generation;
  studioControls();
  feedback("studio-status", "正在读取图案…");
  try {
    const bitmap = await createImageBitmap(file);
    if (ticket !== studio.reading) { bitmap.close(); return; }
    studio.reading = 0;
    studio.art?.close();
    studio.art = bitmap;
    studio.name = file.name.replace(/\.[^.]+$/, "");
    const thumb = byId("studio-thumb");
    if (thumb.src) URL.revokeObjectURL(thumb.src);
    thumb.src = URL.createObjectURL(file);
    thumb.hidden = false;
    label("studio-name", file.name);
    clearStudioOutput();
  } catch {
    if (ticket !== studio.reading) return;
    studio.reading = 0;
    studioControls();
    feedback("studio-status", "无法读取图案，请检查图片后重新选择。", true);
  }
}
studioFile.onchange = () => { studioUpload(studioFile.files[0]); studioFile.value = ""; };
const studioDrop = byId("studio-drop");
studioDrop.ondragover = event => { event.preventDefault(); studioDrop.classList.add("over"); };
studioDrop.ondragleave = () => studioDrop.classList.remove("over");
studioDrop.ondrop = event => {
  event.preventDefault();
  studioDrop.classList.remove("over");
  studioUpload(event.dataTransfer.files[0]);
};
byId("studio-reset").onclick = () => {
  studio.reading = 0;
  studio.art?.close();
  studio.art = null;
  studio.selected.clear();
  const thumb = byId("studio-thumb");
  if (thumb.src) URL.revokeObjectURL(thumb.src);
  thumb.removeAttribute("src");
  thumb.hidden = true;
  label("studio-name", "＋ 上传或拖入图案");
  clearStudioOutput();
};

async function composeVariant(item, art) {
  const canvas = document.createElement("canvas");
  const base = await loadBitmap(templateUrl(item.id));
  let mask;
  try {
    if (item.layered) mask = await loadBitmap("/api/catalog/templates/" + item.id + "/mask");
    drawMockup(canvas, base, art, item, mask);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
    if (!blob) throw new Error("无法生成图片");
    const thumb = document.createElement("canvas");
    const scale = Math.min(1, 440 / Math.max(canvas.width, canvas.height));
    thumb.width = Math.max(1, Math.round(canvas.width * scale));
    thumb.height = Math.max(1, Math.round(canvas.height * scale));
    thumb.getContext("2d").drawImage(canvas, 0, 0, thumb.width, thumb.height);
    const preview = await new Promise(resolve => thumb.toBlob(resolve, "image/png"));
    thumb.width = thumb.height = 0;
    return {blob, preview:preview || blob};
  } finally {
    base.close();
    mask?.close();
    canvas.width = canvas.height = 0;
  }
}

byId("studio-run").onclick = async () => {
  clearStudioOutput();
  const ticket = studio.generation;
  studio.pending = true;
  studioControls();
  const groups = [...studio.selected].map(key => studio.groups.get(key));
  const total = groups.reduce((count, g) => count + g.items.length, 0);
  let done = 0, failed = 0;
  // Release both template bitmaps and the full canvas before decoding the next color.
  for (const group of groups) {
    const row = element("section", "studio-group");
    const grid = element("div", "studio-cards");
    row.append(element("h2","", group.name), grid);
    byId("studio-output").append(row);
    for (const item of group.items) {
      feedback("studio-status", "正在合成 " + (done + failed + 1) + " / " + total + " · " + item.name);
      const card = element("button", "studio-variant");
      card.type = "button";
      grid.append(card);
      try {
        const {blob, preview} = await composeVariant(item, studio.art);
        if (ticket !== studio.generation) return;
        const url = URL.createObjectURL(blob);
        const small = URL.createObjectURL(preview);
        studio.urls.push(url, small);
        const img = element("img");
        img.alt = group.name + " " + item.name;
        img.loading = "lazy";
        img.src = small;
        card.append(img, element("strong", "", item.name));
        card.onclick = () => viewStudioImage(url, group.name, item.name);
        done++;
      } catch {
        if (ticket !== studio.generation) return;
        card.disabled = true;
        card.textContent = item.name + " · 合成失败";
        failed++;
      }
    }
  }
  studio.pending = false;
  studioControls();
  feedback("studio-status", "已合成 " + done + " 款" + (failed ? "，失败 " + failed + " 款" : "") +
    (done ? " · 点击图片可放大或下载" : ""), !!failed);
};

function transformStudioImage() {
  const img = byId("studio-large"), frame = byId("studio-viewport");
  const rotate = studio.angle % 180 !== 0;
  const w = rotate ? img.naturalHeight : img.naturalWidth;
  const h = rotate ? img.naturalWidth : img.naturalHeight;
  if (!w || !h) return;
  const scale = Math.min(frame.clientWidth / w, frame.clientHeight / h) * studio.zoom;
  const x = Math.max(frame.clientWidth, w * scale) / 2;
  const y = Math.max(frame.clientHeight, h * scale) / 2;
  img.style.width = img.naturalWidth * scale + "px";
  img.style.left = x + "px";
  img.style.top = y + "px";
  img.style.transform = "translate(-50%, -50%) rotate(" + studio.angle + "deg)";
  frame.scrollTo(x - frame.clientWidth/2, y - frame.clientHeight/2);
}
function viewStudioImage(url, group, name) {
  studio.zoom = 1;
  studio.angle = 0;
  const title = [...new Set([studio.name, group, name])].join(" · ");
  label("studio-caption", title);
  const img = byId("studio-large");
  img.onload = transformStudioImage;
  img.src = url;
  byId("studio-download").href = url;
  byId("studio-download").download = title + ".png";
  studioBox.showModal();
}
for (const button of studioBox.querySelectorAll("[data-transform]")) button.onclick = () => {
  switch (button.dataset.transform) {
    case "in": studio.zoom = Math.min(5, studio.zoom * 1.25); break;
    case "out": studio.zoom = Math.max(.4, studio.zoom / 1.25); break;
    case "left": studio.angle -= 90; break;
    case "right": studio.angle += 90; break;
    default: studio.zoom = 1; studio.angle = 0;
  }
  transformStudioImage();
};
window.addEventListener("resize", () => { if (studioBox.open) transformStudioImage(); });
studioBox.onclose = () => byId("studio-large").removeAttribute("src");
