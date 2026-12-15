"use strict";

const studio = {
  straps: new Set(), plain: true, skipped: new Set(), groups: new Map(), selected: new Set(), art: null, name: "", generation: 0,
  pending: false, zoom: 1, angle: 0, urls: [], setup: 0, reading: 0
};
const studioFile = byId("studio-file");
const studioBox = byId("studio-lightbox");

function selectedStraps() {
  const choices = (catalogState.straps || []).filter(item => studio.straps.has(item.id));
  return studio.plain || !choices.length ? [null,...choices] : choices;
}
function renderStraps() {
  const box = byId("studio-straps");
  box.replaceChildren(...[null,...catalogState.straps].map(item => {
    const button = element("button");
    button.type = "button";
    if (item) button.append(catalogThumb(strapUrl(item)));
    button.append(item ? item.name+" · "+item.audience : "不加挂绳");
    button.setAttribute("aria-pressed", String(item ? studio.straps.has(item.id) : studio.plain));
    button.onclick = () => {
      if (!item) studio.plain = !studio.plain;
      else if (studio.straps.has(item.id)) studio.straps.delete(item.id);
      else {
        if (!studio.straps.size) studio.plain = false;
        studio.straps.add(item.id);
      }
      if (!studio.straps.size) studio.plain = true;
      renderStraps();
      clearStudioOutput();
    };
    return button;
  }));
  if (!catalogState.straps.length) box.append(element("small","","可在管理设置中添加挂绳"));
}
byId("strap-clear").onclick = () => {
  studio.straps.clear();
  studio.plain = true;
  renderStraps();
  clearStudioOutput();
};
function chosenGroups() {
  return [...studio.selected].map(key => studio.groups.get(key))
    .map(group => ({name:group.name, items:group.items.filter(item=>!studio.skipped.has(item.id))}))
    .filter(group => group.items.length);
}
function colorChoices() {
  const box = byId("studio-colors");
  box.replaceChildren();
  for (const key of studio.selected) {
    const group = studio.groups.get(key);
    if (group.items.length < 2) continue;
    const line = element("div");
    line.append(element("strong","",group.name));
    for (const item of group.items) {
      const opt = element("label"), check = element("input");
      check.type = "checkbox";
      check.checked = !studio.skipped.has(item.id);
      check.onchange = () => {
        if (check.checked) studio.skipped.delete(item.id);
        else studio.skipped.add(item.id);
        clearStudioOutput();
      };
      opt.append(check,item.name);
      line.append(opt);
    }
    box.append(line);
  }
}
function studioControls() {
  const count = selectedStraps().length * chosenGroups().reduce((n, group) => n + group.items.length, 0);
  byId("studio-run").disabled = !studio.art || !count || count > 64 || studio.pending || !!studio.reading;
  if (count>64) feedback("studio-status","当前共 "+count+" 个组合，每次最多合成 64 款，请减少材质或挂绳。",true);
  if (!count && studio.selected.size) feedback("studio-status","请至少选择一个颜色。");
  label("studio-run", studio.reading ? "读取中…" : studio.pending ? "正在合成…" : count ? "合成 " + count + " 款" : "合成预览");
  label("studio-all", studio.selected.size && studio.selected.size === studio.groups.size ? "取消全选" : "全选");
  byId("studio-all").disabled = !studio.groups.size;
  for (const button of byId("studio-groups").children) {
    button.setAttribute("aria-pressed", String(studio.selected.has(button.value)));
  }
}

function clearStudioOutput() {
  studio.generation++;
  resetReview();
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
  loadReviewModels(setup);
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
    studio.straps = new Set([...studio.straps].filter(id=>catalogState.straps.some(item=>item.id===id)));
    if (!studio.straps.size) studio.plain = true;
    renderStraps();
    studio.selected = new Set([...studio.selected].filter(key => groups.has(key)));
    byId("studio-groups").replaceChildren(...Array.from(groups, ([key, group]) => {
      const button = element("button", "", group.name + " · " + group.items.length + " 款");
      button.type = "button";
      button.value = key;
      button.onclick = () => {
        if (studio.selected.has(key)) studio.selected.delete(key);
        else studio.selected.add(key);
        for (const item of group.items) studio.skipped.delete(item.id);
        colorChoices();
        clearStudioOutput();
      };
      return button;
    }));
    studio.skipped.clear();
    colorChoices();
    clearStudioOutput();
  } catch (error) { feedback("studio-status", error.message, true); }
}
byId("studio-all").onclick = () => {
  studio.selected = studio.selected.size === studio.groups.size ? new Set() : new Set(studio.groups.keys());
  studio.skipped.clear();
  colorChoices();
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
  studio.skipped.clear();
  colorChoices();
  studio.straps.clear();
  studio.plain = true;
  renderStraps();
  const thumb = byId("studio-thumb");
  if (thumb.src) URL.revokeObjectURL(thumb.src);
  thumb.removeAttribute("src");
  thumb.hidden = true;
  label("studio-name", "＋ 上传或拖入图案");
  clearStudioOutput();
};

function addStrap(canvas, strap, image) {
  const w = canvas.width, h = canvas.height;
  if (strap.mode==="overlay") {
    canvas.getContext("2d").drawImage(image,0,0,w,h);
    return canvas;
  }
  const sheet = document.createElement("canvas");
  const side = Math.round(w*.56);
  sheet.width = w + side;
  sheet.height = h;
  const ctx = sheet.getContext("2d");
  ctx.fillStyle = "#fff";
  ctx.fillRect(0,0,sheet.width,h);
  ctx.drawImage(canvas,0,0);
  const k = Math.min(side*.94/image.width,h*.94/image.height);
  ctx.drawImage(image,w+(side-image.width*k)/2,(h-image.height*k)/2,image.width*k,image.height*k);
  canvas.width = canvas.height = 0;
  return sheet;
}

async function composeVariant(item, art, strap) {
  let canvas = document.createElement("canvas");
  let accessory;
  const base = await loadBitmap(templateUrl(item.id));
  let mask;
  try {
    if (item.layered) mask = await loadBitmap("/api/catalog/templates/" + item.id + "/mask");
    drawMockup(canvas, base, art, item, mask);
    if (strap) {
      accessory = await loadBitmap(strapUrl(strap));
      canvas = addStrap(canvas,strap,accessory);
    }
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
    accessory?.close();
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
  const groups = chosenGroups();
  const straps = selectedStraps();
  const total = straps.length * groups.reduce((count, g) => count + g.items.length, 0);
  byId("studio-results").classList.toggle("compact",total/straps.length<=3);
  let done = 0, failed = 0;
  // Release both template bitmaps and the full canvas before decoding the next color.
  for (const group of groups) {
    const row = element("section", "studio-group");
    const grid = element("div", "studio-cards");
    row.append(element("h2","", group.name), grid);
    byId("studio-output").append(row);
    for (const color of group.items) for (const strap of straps) {
      const item = {...color, strapId:strap?.id || 0, strapRevision:strap?.revision || 0,
        name:color.name+(strap?" · "+strap.name : straps.length>1?" · 裸壳":"")};
      feedback("studio-status", "正在合成 " + (done + failed + 1) + " / " + total + " · " + item.name);
      const card = element("button", "studio-variant");
      card.type = "button";
      const wrapper = element("div","studio-option");
      wrapper.append(card);
      grid.append(wrapper);
      try {
        const {blob, preview} = await composeVariant(item, studio.art, strap);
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
        registerVariant(wrapper,item,preview,small);
        addProductAction(wrapper,blob);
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
  byId("product-bar").hidden = !done;
  byId("studio-review").hidden = !done;
  reviewControls();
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

const review = {variants:[], running:false, config:null, error:"", scores:[]};
const reviewModel = byId("review-model");
const reviewStart = byId("review-start");

async function loadReviewModels(setup) {
  review.config = null;
  review.error = "";
  try {
    const config = await api("/api/ai/mockup-score");
    if (studio.setup !== setup) return;
    const old = reviewModel.value;
    review.config = config;
    const draw=byId("product-model"), previous=draw.value;
    draw.replaceChildren(...config.draw.map(name=>new Option(name,name)));
    if (config.draw.includes(previous)) draw.value=previous;
    reviewModel.replaceChildren(...config.models.map(name => new Option(name,name)));
    if (config.models.includes(old)) reviewModel.value = old;
  } catch (err) {
    if (studio.setup !== setup) return;
    review.error = err.message;
  }
  reviewControls();
}

function addProductAction(wrapper,blob) {
  const button=element("button","product-generate","生成主图 1:1");
  button.type="button";
  button.title="使用当前款式和图案，调用视觉及绘图模型，可能产生费用";
  const result=element("div","product-result");
  result.setAttribute("role","status");
  wrapper.append(button,result);
  const ticket=studio.generation;
  button.onclick=async()=>{
    if(button.disabled) return;
    button.disabled=true;
    let submitted=false;
    try {
      if(!review.config?.configured) throw new Error("请先配置 AI 接口");
      const form=new FormData();
      form.set("tool","t2i");
      form.set("product","1");
      form.set("chat_model",reviewModel.value);
      form.set("draw_model",byId("product-model").value);
      form.append("images",blob,"mockup.png");
      const art=await reviewArt(studio.art);
      if(ticket!==studio.generation) return;
      form.append("images",art,"art.jpg");
      result.textContent="正在提交…";
      const {id}=await api("/api/ai/jobs",{method:"POST",headers:{"X-NAS-CSRF":workspaceAccount.csrf},body:form});
      submitted=true;
      for(let i=0;i<420 && ticket===studio.generation;i++){
        await new Promise(resolve=>setTimeout(resolve,2400));
        if(ticket!==studio.generation) return;
        const job=await api("/api/ai/jobs/"+id+"/status");
        if(job.url){
          const image=element("img"),link=element("a","text-button","下载主图");
          image.src=job.url;
          image.alt="商品主图";
          link.href=job.url+"?download=1";
          const view=element("a");
          view.href=job.url;
          view.target="_blank";
          view.rel="noopener";
          view.append(image);
          result.replaceChildren(view,link);
          button.textContent="重新生成主图";
          return;
        }
        if(!["queued","running"].includes(job.state)){
          submitted=false;
          throw new Error(job.problem||"任务已停止");
        }
        result.textContent=job.state==="queued"?"已排队":"分析与绘图中…";
      }
      result.textContent="请在 AI 工作区查看进度";
    }catch(err){
      result.textContent=submitted?"请在 AI 工作区核对任务后再试":err.message;
    }finally{button.disabled=false;}
  };
}

function clearScores() {
  review.scores = [];
  byId("review-profile").replaceChildren();
  byId("review-list").replaceChildren();
  for (const v of review.variants) v.score.textContent = "";
}
function resetReview() {
  review.running = false;
  review.variants = [];
  clearScores();
  byId("product-bar").hidden = true;
  byId("studio-review").hidden = true;
}
function registerVariant(wrapper,item,preview,small) {
  const option = element("label","variant-check");
  const check = element("input");
  check.type = "checkbox";
  check.checked = true;
  check.onchange = () => { clearScores(); reviewControls(); };
  const score = element("strong");
  option.append(check,"参与评分",score);
  wrapper.append(option);
  review.variants.push({item,preview,small,check,score});
}
function reviewControls() {
  const count = review.variants.filter(v => v.check.checked).length;
  const issue = review.error || (!review.config ? "正在读取模型…" :
    !review.config.configured ? "请管理员先在「AI 接口与存档」配置 API Key。" :
    !reviewModel.value ? "暂无可用模型。" : "");
  reviewStart.disabled = review.running || !count || !!issue;
  reviewModel.disabled = review.running;
  for (const v of review.variants) v.check.disabled = review.running;
  reviewStart.textContent = review.running ? "评分中…" : "评分 · " + count + " 款";
  if (!review.running) feedback("review-status",issue || (count ?
    "勾选款式 · 每批最多 4 款 · 预计调用 " + Math.ceil(count/4) + " 次" : "请在下方勾选参与评分的款式。"),!!issue);
}
reviewModel.onchange = () => { clearScores(); reviewControls(); };

function reviewArt(art) {
  const canvas = document.createElement("canvas");
  const scale = Math.min(1,1024 / Math.max(art.width,art.height));
  canvas.width = Math.max(1,Math.round(art.width * scale));
  canvas.height = Math.max(1,Math.round(art.height * scale));
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#e9e9e9";
  ctx.fillRect(0,0,canvas.width,canvas.height);
  ctx.drawImage(art,0,0,canvas.width,canvas.height);
  return new Promise(resolve => canvas.toBlob(resolve,"image/jpeg",.91));
}

function renderReview(result) {
  if (!review.scores.length) {
    for (const [key,name] of Object.entries({motif:"图案与主色",style:"视觉风格",audience:"潜在人群与场景"})) {
      const block = element("div");
      block.append(element("strong","",name),element("p","",result.profile[key]));
      byId("review-profile").append(block);
    }
  }
  review.scores.push(...result.items);
  const ordered = review.scores.slice().sort((a,b) => b.score-a.score);
  const axes = {color:"配色",style:"材质风格",layout:"构图",audience:"人群"};
  byId("review-list").replaceChildren(...ordered.map(row => {
    const variant = review.variants.find(v => v.item.id === row.id && v.item.strapId === (row.strap_id || 0));
    const group = variant.item.product_group;
    const name = [group,variant.item.name].filter(Boolean).join(" · ");
    variant.score.textContent = row.score + " 分";
    const container = element("article","review-result");
    const photo = element("button");
    photo.type = "button";
    photo.onclick = () => variant.check.closest(".studio-option").querySelector(".studio-variant").click();
    const img = element("img");
    img.src = variant.small;
    img.alt = "放大 " + name;
    photo.append(img);
    const number = element("div","review-total");
    number.append(element("strong","",String(row.score)),element("small",""," / 100"));
    const body = element("div");
    const metrics = element("div","review-metrics");
    for (const [key,axis] of Object.entries(axes)) {
      const metric = element("span","",axis + " " + row.scores[key]);
      metric.title = "权重 " + review.config.weights[key] + "%";
      metrics.append(metric);
    }
    body.append(element("strong","",name),metrics,element("p","",row.reason),
      element("p","review-advice","建议 · " + row.suggestion));
    container.append(photo,number,body);
    return container;
  }));
}

reviewStart.onclick = async () => {
  if (reviewStart.disabled) return;
  const ticket = studio.generation;
  const selected = review.variants.filter(v => v.check.checked);
  clearScores();
  review.running = true;
  reviewControls();
  let issue = "";
  try {
    const art = await reviewArt(studio.art);
    if (!art) throw new Error("图案处理失败，请重新上传。");
    for (let n=0; n<selected.length; n+=4) {
      if (ticket !== studio.generation || state.view !== "mockups") return;
      const form = new FormData();
      form.set("model",reviewModel.value);
      form.set("art",art,"art.jpg");
      for (const v of selected.slice(n,n+4)) {
        form.append("ids",v.item.id);
        form.append("straps",v.item.strapId);
        form.append("versions",v.item.revision+"-"+v.item.strapRevision);
        form.append("renders",v.preview,"preview.png");
      }
      feedback("review-status","正在分析图案与样机 · 第 " + (n/4+1) + " / " + Math.ceil(selected.length/4) + " 批");
      const result = await api("/api/ai/mockup-score",{method:"POST",body:form,
        headers:{"X-NAS-CSRF":workspaceAccount.csrf}});
      if (ticket !== studio.generation) return;
      renderReview(result);
    }
  } catch (err) { issue = err.message; }
  finally {
    if (ticket === studio.generation) {
      review.running = false;
      reviewControls();
      feedback("review-status",issue || ("已评 " + review.scores.length + " 款 · 按总分排序 · 配色 35% / 材质风格 30% / 构图 20% / 人群 15%"),!!issue);
    }
  }
};
