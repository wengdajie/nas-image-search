"use strict";

const aiForm = byId("ai-submit");
const aiSettingsForm = byId("ai-settings-form");
const aiState = {
  catalog: null, selected: "home", rendered: null, files: [], previews: [], drafts: new Map(),
  jobs: [], jobFilter: "all", jobSignature: "", jobTimer: 0, modelTimer: 0, opened: new Set(), submitting: new Set()
};
const aiDescriptions = {
  t2i:"提示词与参考图生成", titles:"识别关键词、优化标题并导出 XLSX",
  fission:"图案分析与多种变体", alphabet:"参考图风格与 A–Z 字母",
  pattern:"从产品图重建平面印花", lineart:"生成纯白背景黑白线稿"
};
const aiIcons = {home:"⌂",t2i:"✦",titles:"≡",fission:"ϟ",alphabet:"A",pattern:"◇",lineart:"✎"};
const aiBatchTools = new Set(["titles","fission","pattern","lineart"]);
const aiSubmitLabels = {t2i:"立即生成",titles:"4. 批量优化",fission:"2. 批量生成",alphabet:"批量生成 A–Z",pattern:"批量提取",lineart:"批量生成"};
let aiInputId = 0;
const activeJobs = new Set(["queued","running"]);
const statusNames = {queued:"排队中",running:"运行中",done:"已完成",error:"失败",partial:"部分完成",
  cancelled:"已停止",skipped:"未执行"};

function aiField(container,title,name,kind,settings={}) {
  const wrap = element("label","",title);
  const field = element(kind);
  field.name = name;
  Object.assign(field,settings);
  wrap.append(field);
  container.append(wrap);
  return field;
}

function setAiOptions(field,values,selected) {
  const choices = Array.isArray(values) ? values.map(value=>[value,value]) : Object.entries(values);
  field.replaceChildren(...choices.map(([value,description])=>new Option(description,value)));
  if (choices.some(([value])=>value===selected)) field.value = selected;
}

function aiSelect(container,title,name,values,selected) {
  const field = aiField(container,title,name,"select");
  setAiOptions(field,values,selected);
  return field;
}

function displayModelStatus(info) {
  const message = info.error || (info.running ? "正在同步模型目录…" :
    info.updated ? "更新于 " + new Date(info.updated*1000).toLocaleString("zh-CN") : "当前使用内置模型目录");
  const counts = "绘图 " + info.counts.draw + " · 识图 " + info.counts.chat;
  for (const id of ["ai-model-status","ai-settings-model-status"]) feedback(id,counts+" · "+message,Boolean(info.error));
  const admin=workspaceAccount.role==="admin";
  byId("ai-model-sync").hidden=!admin;
  byId("ai-home-admin").hidden=!admin;
  for (const id of ["ai-model-sync","ai-model-sync-settings"]) byId(id).disabled = info.running;
}

function updateAiModelFields() {
  const cfg = aiState.catalog;
  if (!cfg) return;
  for (const [name,values] of [["draw_model",cfg.draw],["chat_model",cfg.chat]]) {
    const select = aiForm.elements.namedItem(name);
    if (select) setAiOptions(select,values,select.value);
  }
  updateAiSizes();
  for (const field of aiForm.querySelectorAll("select[data-model]")) {
    const options=field.dataset.model==="draw_model" ? cfg.draw : cfg.chat;
    setAiOptions(field,options,field.value);
  }
}

function updateAiSizes() {
  const model = aiForm.elements.draw_model?.value;
  const size = aiForm.elements.image_size;
  if (model && size) setAiOptions(size,aiState.catalog.model_metadata[model]?.sizes || ["1K"],size.value);
}

async function readAiCatalog() {
  const cfg = await api("/api/ai/workflows");
  aiState.catalog = cfg;
  displayModelStatus(cfg.model_status);
  label("ai-home-key",cfg.configured ? "已配置" : "等待管理员配置");
  feedback("ai-config-state",cfg.configured ? "API Key 已配置" : "API Key 尚未配置");
  if (aiState.rendered) updateAiModelFields();
  return cfg;
}

async function waitForModels() {
  clearTimeout(aiState.modelTimer);
  try {
    const cfg = await readAiCatalog();
    if (cfg.model_status.running) aiState.modelTimer = setTimeout(waitForModels,1500);
  } catch (error) {
    feedback(state.view==="settings" ? "ai-settings-model-status":"ai-model-status",error.message,true);
    for (const id of ["ai-model-sync","ai-model-sync-settings"]) byId(id).disabled=false;
  }
}

async function syncAiModels() {
  for (const id of ["ai-model-sync","ai-model-sync-settings"]) byId(id).disabled=true;
  try {
    displayModelStatus(await api("/api/admin/ai/models/sync",{method:"POST",headers:workspaceHeaders()}));
    await waitForModels();
  } catch (error) {
    feedback(state.view==="settings" ? "ai-settings-model-status":"ai-model-status",error.message,true);
    for (const id of ["ai-model-sync","ai-model-sync-settings"]) byId(id).disabled=false;
  }
}
byId("ai-model-sync").onclick = syncAiModels;
byId("ai-model-sync-settings").onclick = syncAiModels;

function saveAiDraft() {
  if (!aiState.rendered) return;
  const values = {};
  for (const field of aiForm.elements) {
    if (!field.name || field.type==="file" || field.type==="submit") continue;
    values[field.name] = field.type==="checkbox" ? field.checked : field.value;
  }
  aiState.drafts.set(aiState.rendered,{values,files:aiState.files.slice()});
}

function aiLimit() {
  return aiState.selected==="t2i" ? 10 : aiState.selected==="alphabet" ? 1 : 24;
}

function refreshAiUploads() {
  for (const url of aiState.previews) URL.revokeObjectURL(url);
  aiState.previews = [];
  const list = byId("ai-upload-list");
  const selected = aiState.files.filter(item=>item.selected).length;
  label("ai-upload-count", selected+" / "+aiState.files.length+" 已选");
  byId("ai-upload-actions").hidden = !aiState.files.length;
  const batch=aiBatchTools.has(aiState.selected);
  list.replaceChildren(...aiState.files.map((item,index)=>{
    const row = element(batch ? "tr" : "li",batch ? "" : "ai-upload");
    const labelNode = element("label");
    const checkbox = element("input");
    checkbox.type="checkbox";
    checkbox.checked=item.selected;
    checkbox.setAttribute("aria-label","选中 "+item.file.name);
    checkbox.onchange=()=>{item.selected=checkbox.checked; refreshAiSubmitCount();};
    labelNode.append(checkbox,element("span","",item.file.name));
    const thumb = element("img");
    thumb.alt="";
    thumb.loading="lazy";
    thumb.src=URL.createObjectURL(item.file);
    aiState.previews.push(thumb.src);
    const remove = catalogButton("移除",()=>{
      aiState.files.splice(index,1);
      refreshAiUploads();
    });
    if (batch) {
      checkbox.addEventListener("change",()=>aiPaintRow(item));
      const original=element("div","ai-table-original");
      const preview=element("a");
      preview.href=thumb.src;
      preview.target="_blank";
      preview.rel="noopener";
      preview.setAttribute("aria-label","查看原图 "+item.file.name);
      preview.append(thumb);
      original.append(preview,labelNode);
      aiBuildRow(row,item,index,original,remove);
    } else row.append(thumb,labelNode,remove);
    return row;
  }));
  if (batch) {
    byId("ai-upload-table").querySelector("table").hidden=!aiState.files.length;
    byId("ai-upload-table").querySelector(".ai-empty").hidden=Boolean(aiState.files.length);
    aiState.files.forEach(aiPaintRow);
    byId("ai-output-content").hidden=Boolean(aiState.files.length);
  } else byId("ai-output-content").hidden=false;
  refreshAiSubmitCount();
}

function refreshAiSubmitCount() {
  const count=aiState.files.filter(item=>item.selected).length;
  label("ai-upload-count",count+" / "+aiState.files.length+" 已选");
  const action=aiSubmitLabels[aiState.selected];
  aiForm.querySelector("[type=submit]").textContent=count ? action+"（"+count+" 张）" : action;
}

function remixArtwork(file) {
  showAiTool("fission");
  if (aiState.files.length >= aiLimit()) {
    feedback("ai-task-feedback","AI 裂变批次已满，请先移除部分参考图后再添加。",true);
    return;
  }
  addAiFiles([file]);
  const item = aiState.files.find(row => row.file === file);
  if (item) {
    aiWriteValue(item, "use_reference", "yes");
    feedback("ai-task-feedback", "已带入 " + file.name + "，可提取提示词或直接编辑。");
    byId("ai-row-"+item.id)?.scrollIntoView({block:"nearest"});
  }
}

function addAiFiles(items) {
  const selected=Array.from(items).filter(file=>file.size>0);
  if (aiLimit()===1 && selected.length) aiState.files=[];
  const signature=file=>[file.name,file.size,file.lastModified].join("\0");
  const existing=new Set(aiState.files.map(item=>signature(item.file)));
  for (const file of selected) {
    const id=signature(file);
    if (!existing.has(id) && aiState.files.length<aiLimit()) {
      existing.add(id);
      const tool=aiState.selected;
      const values={};
      const item={file,selected:true,id:++aiInputId,values};
      if (aiBatchTools.has(tool)) {
        for (const [key] of aiRowColumns(tool,aiState.catalog)) values[key]=aiRowValue(item,key);
        if (tool==="titles") values.basic=aiTitleText(item);
      }
      aiState.files.push(item);
      if (tool==="alphabet") item.letters={};
    }
  }
  if (selected.length>aiLimit() || aiState.files.length===aiLimit()) {
    feedback("ai-task-feedback","此功能一批可选择 "+aiLimit()+" 张参考图。");
  }
  refreshAiUploads();
  if (aiState.selected==="alphabet") {
    aiForm.elements.prompt.value="";
    const latest=aiState.jobs.find(job=>job.tool==="alphabet" && job.stage==="all");
    renderAiOutput("alphabet",latest);
  }
}

function buildAiUploads(fields,tool) {
  const uploader=element("section","ai-drop");
  uploader.id="ai-uploader";
  const batch=aiBatchTools.has(tool);
  const title={t2i:"上传参考图（可选）",titles:"1. 导入图片",alphabet:"1. 上传参考风格图",pattern:"上传实物图"}[tool] || "导入参考图";
  const input=aiField(uploader,title,"images","input",{
    type:"file",accept:".jpg,.jpeg,.png,.webp,.gif,.tif,.tiff,.bmp",multiple:tool!=="alphabet"
  });
  input.onchange=()=>{addAiFiles(input.files);input.value="";};
  const bar=element("div","ai-upload-actions");
  bar.id="ai-upload-actions";
  const count=element("span","feedback"); count.id="ai-upload-count";
  bar.append(count,catalogButton("全选",()=>{aiState.files.forEach(item=>item.selected=true);refreshAiUploads();}),
    catalogButton("反选",()=>{aiState.files.forEach(item=>item.selected=!item.selected);refreshAiUploads();}),
    catalogButton("清空",()=>{aiState.files=[];refreshAiUploads();}));
  uploader.append(element("p","feedback","可拖入图片，每批最多 "+aiLimit()+" 张，提交上限 32 MB。"),bar);
  if (batch) {
    aiBatchRowTable(tool);
  } else {
    const list=element("ul","ai-upload-list");
    list.id="ai-upload-list";
    uploader.append(list);
  }
  const dropTarget=batch ? aiForm : uploader;
  dropTarget.ondragover=event=>{event.preventDefault();dropTarget.classList.add("is-dragging");};
  dropTarget.ondragleave=event=>{if(!dropTarget.contains(event.relatedTarget)) dropTarget.classList.remove("is-dragging");};
  dropTarget.ondrop=event=>{event.preventDefault();dropTarget.classList.remove("is-dragging");addAiFiles(event.dataTransfer.files);};
  fields.append(uploader);
}

function aiCell(content) {
  const cell=element("td");
  cell.append(content);
  return cell;
}

function aiTable(headings) {
  const table=element("table","ai-table");
  const row=table.createTHead().insertRow();
  for (const heading of headings) {
    const cell=element("th","",heading);
    cell.scope="col";
    row.append(cell);
  }
  table.createTBody();
  return table;
}

function showAiTool(tool) {
  saveAiDraft();
  const cfg=aiState.catalog;
  const isTool=Boolean(cfg?.tools[tool]);
  aiState.selected=tool;
  aiState.rendered=isTool ? tool : null;
  for (const button of byId("ai-tools").children) button.setAttribute("aria-pressed",String(button.value===tool));
  byId("ai-assets-open").setAttribute("aria-pressed",String(tool==="assets"));
  byId("ai-home").hidden=tool!=="home";
  byId("ai-assets").hidden=tool!=="assets";
  byId("ai-editor").hidden=!isTool;
  if (tool!=="assets") byId(isTool ? "ai-editor-queue" : "ai-home-queue").append(byId("ai-queue"));
  if (!isTool) {
    for (const url of aiState.previews) URL.revokeObjectURL(url);
    aiState.previews=[];
    showAiJobs();
    return;
  }
  const draft=aiState.drafts.get(tool);
  aiState.files=draft?.files || [];
  label("ai-current-tool",cfg.tools[tool]);
  label("ai-output-title",tool==="alphabet" ? "生成结果（A–Z）" : aiBatchTools.has(tool) ? "批处理结果" : "生成结果");
  byId("ai-tool-body").dataset.tool=tool;
  aiForm.ondragover=aiForm.ondragleave=aiForm.ondrop=null;
  aiForm.classList.remove("is-dragging");
  byId("ai-upload-table").replaceChildren();
  const fields=byId("ai-fields");
  const params=element("div","ai-parameters");
  fields.replaceChildren();
  aiForm.elements.tool.value=tool;
  buildAiUploads(fields,tool);
  fields.append(params);
  if (tool==="t2i") {
    const text=aiField(params,"提示词","prompt","textarea",{rows:5,required:true,maxLength:30000});
    const presets=aiSelect(params,"内置提示词","preset",Object.fromEntries([["","选择预设"],...cfg.presets.map((item,index)=>[String(index),item.title])]));
    const promptPreview=element("details","ai-prompt-settings");
    const previewText=element("pre","ai-prompt-preview");
    promptPreview.append(element("summary","","提示词实时浏览"),previewText);
    const syncPrompt=()=>{previewText.textContent=text.value || "输入提示词或选择预设。";};
    text.addEventListener("input",syncPrompt);
    presets.onchange=()=>{
      if(presets.value!=="") text.value=cfg.presets[Number(presets.value)].text;
      syncPrompt();
    };
    promptPreview.addEventListener("toggle",syncPrompt);
    params.append(promptPreview);
  }
  if (tool!=="titles") {
    const model=aiSelect(params,"绘图模型","draw_model",cfg.draw);
    model.onchange=updateAiSizes;
    aiSelect(params,"画幅","ratio",cfg.ratios,tool==="lineart" ? "auto" : "1:1");
    if (["t2i","fission"].includes(tool)) aiSelect(params,"分辨率","image_size",cfg.model_metadata[model.value]?.sizes || ["1K"]);
    if (tool!=="lineart") aiField(params,"透明背景","transparent","input",{type:"checkbox",value:"yes"});
  }
  if (["titles","fission","alphabet"].includes(tool)) aiSelect(params,"识图模型","chat_model",cfg.chat);
  if (tool==="titles") {
    aiSelect(params,"销售平台","platform",cfg.platforms);
    const bulk=element("details","ai-prompt-settings ai-title-bulk");
    bulk.open=true;
    bulk.append(element("summary","","默认词与批量填充"));
    const bulkFields=element("div","ai-parameters");
    for (const key of aiEditableTitleFields) aiField(bulkFields,cfg.title_fields[key],key,"input",{maxLength:1000});
    aiSelect(bulkFields,"填充方式","fill_mode",{replace:"覆盖选中行",append:"追加至选中行"});
    bulk.append(bulkFields,catalogButton("填充选中行",()=>aiTitleFill()));
    params.append(bulk);
    aiTitleWordFields();
  }
  if (tool==="fission") {
    aiSelect(params,"裂变方式","mode",cfg.fission);
    aiField(params,"每张生成数量","count","input",{type:"number",min:"1",max:"20",value:"1"});
    aiField(params,"生成时附带原图","use_reference","input",{type:"checkbox",value:"yes"});
  }
  if (tool==="alphabet") {
    aiField(params,"字母","letters","input",{value:"ABCDEFGHIJKLMNOPQRSTUVWXYZ",required:true,maxLength:52});
    aiSelect(params,"渲染方式","style",{flat:"平面",line:"线稿",dimensional:"立体"});
  }
  if (tool==="pattern") aiSelect(params,"图案提取方式","extraction",cfg.patterns);
  if (tool==="alphabet") {
    aiField(params,"2. AI 风格分析与提示词","prompt","textarea",{rows:5,maxLength:30000,
      placeholder:"分析参考图后在这里调整风格提示词"});
  }
  if (tool==="lineart") aiField(params,"全局提示词","prompt","textarea",{rows:2,maxLength:30000,value:cfg.prompts.lineart});
  if (["titles","fission","alphabet"].includes(tool)) aiPromptSettings(params,tool);
  aiBuildStages(tool);
  for (const [name,value] of Object.entries(draft?.values || {})) {
    const field=aiForm.elements.namedItem(name);
    if (field?.type==="checkbox") field.checked=value;
    else if (field?.tagName==="SELECT") {
      if ([...field.options].some(option=>option.value===value)) field.value=value;
    } else if (field) field.value=value;
  }
  updateAiSizes();
  aiForm.querySelector("[type=submit]").disabled=!cfg.configured || aiState.submitting.has(tool);
  feedback("ai-task-feedback","");
  refreshAiUploads();
  showAiJobs();
}

byId("ai-assets-open").onclick=()=>showAiTool("assets");
byId("ai-home-admin").onclick=()=>{
  catalogState.active="ai";
  byId("catalog-open").click();
};

async function loadAiWorkflows() {
  try {
    const cfg=await readAiCatalog();
    const makeButton=(tool,title,card)=>{
      const button=element("button",card ? "ai-tool" : "ai-nav-button");
      const icon=element("span","ai-nav-icon",aiIcons[tool]);
      icon.setAttribute("aria-hidden","true");
      button.type="button";
      button.value=tool;
      button.append(icon,element("strong","",title));
      if (card) button.append(element("span","ai-card-description",aiDescriptions[tool]));
      button.onclick=()=>showAiTool(tool);
      return button;
    };
    const tools=Object.keys(aiDescriptions).filter(tool=>tool in cfg.tools).map(tool=>[tool,cfg.tools[tool]]);
    byId("ai-tools").replaceChildren(makeButton("home","首页",false),...tools.map(([tool,title])=>makeButton(tool,title,false)));
    byId("ai-tool-cards").replaceChildren(...tools.map(([tool,title])=>makeButton(tool,title,true)));
    showAiTool(aiState.selected);
    if (cfg.model_status.running) waitForModels();
  } catch (error) { feedback("ai-config-state",error.message,true); }
  pollAiJobs();
}

async function stopAiJob(job) {
  try {
    await api("/api/ai/jobs/"+job.id+"/stop",{method:"POST",headers:workspaceHeaders()});
    await pollAiJobs();
  } catch (error) { feedback(aiState.rendered ? "ai-task-feedback" : "ai-queue-feedback",error.message,true); }
}

function aiDownload(file,title) {
  const link=element("a","button secondary",title);
  link.href=file.url+"?download=1";
  return link;
}

function aiPreview(file,className="") {
  const link=element("a",className);
  link.href=file.url;
  link.target="_blank";
  link.rel="noopener";
  const image=element("img");
  image.src=file.url;
  image.alt=file.name;
  image.loading="lazy";
  link.append(image);
  return link;
}

function renderAiOutput(tool,job) {
  if (!tool) return;
  const output=byId("ai-output-content");
  const actions=byId("ai-output-actions");
  actions.replaceChildren();
  const artifacts=job?.artifacts || [];
  if (job) {
    const status=job.stop_requested && activeJobs.has(job.state) ? "停止后续项" : statusNames[job.state];
    const stage=job.stage==="all" ? "" : aiStageNames[job.stage]+" · ";
    actions.append(element("span","feedback",stage+status+" · "+job.done+"/"+job.total));
    if (activeJobs.has(job.state) && !job.stop_requested) {
      actions.append(catalogButton(job.state==="queued" ? "取消排队" : "完成当前项后停止",()=>stopAiJob(job)));
    }
    if (artifacts.length) {
      if (tool==="titles") actions.append(aiDownload(artifacts[0],"导出 Excel"));
      const archive=element("a","button secondary","下载整批 ZIP");
      archive.href="/api/ai/jobs/"+job.id+"/archive";
      actions.append(archive);
    }
  }
  if (tool==="alphabet") {
    const letters=element("div","ai-letter-grid");
    for (const letter of "ABCDEFGHIJKLMNOPQRSTUVWXYZ") {
      const tile=element("div","ai-letter-tile");
      const reference=aiState.files[0];
      const file=reference ? reference.letters?.[letter] : artifacts.find(item=>item.name.startsWith(letter+"-"));
      const entry=job?.stage==="all" && job.entries.find(item=>item.label===letter);
      const symbol=element("strong","",letter);
      if (file) tile.append(aiPreview(file),symbol,aiDownload(file,"下载 "+letter));
      else tile.append(symbol);
      if (reference) {
        const retry=catalogButton(file ? "重跑" : "生成",()=>submitAi("all",[reference],letter));
        retry.setAttribute("aria-label","生成字母 "+letter);
        tile.append(retry);
      }
      if (entry) tile.append(element("span","feedback",entry.error || statusNames[entry.state]));
      letters.append(tile);
    }
    output.replaceChildren(letters);
  } else if (tool==="t2i" && artifacts.length) {
    const stage=element("div","ai-image-stage");
    for (const file of artifacts) stage.append(aiPreview(file),aiDownload(file,"下载图片"));
    stage.append(catalogButton("重新生成",()=>submitAi("all")));
    output.replaceChildren(stage);
  } else if (aiBatchTools.has(tool) && job?.entries.length) {
    const headings={
      titles:["序号","文件名","识别关键词","基础标题","AI 优化标题","状态"],
      fission:["序号","原图文件名","裂变进度","AI 绘图结果"],
      pattern:["序号","原图文件名","处理状态","提取结果"],
      lineart:["序号","原图文件名","处理状态","黑白线稿"]
    };
    const table=aiTable(headings[tool]);
    const titleCells=[];
    for (const entry of job.entries) {
      const status=element("div","",statusNames[entry.state]+" · "+entry.done+"/"+entry.total);
      if (entry.error) status.append(element("p","feedback",entry.error));
      const row=table.tBodies[0].insertRow();
      row.append(aiCell(String(entry.position+1)),aiCell(entry.label));
      if (tool==="titles") {
        const cells=["vision","basic","optimized"].map(key=>aiCell(entry.values[key] || "—"));
        row.append(...cells,aiCell(status));
        if (entry.done) titleCells.push(cells);
        continue;
      }
      const result=element("div","ai-row-results");
      const prefix=String(entry.position+1).padStart(2,"0")+"-";
      for (const file of artifacts.filter(item=>item.name.startsWith(prefix))) {
        result.append(aiPreview(file),aiDownload(file,"下载"));
      }
      if (!result.childElementCount) result.textContent="—";
      row.append(aiCell(status),aiCell(result));
    }
    const scroll=element("div","ai-table-scroll");
    scroll.append(table);
    output.replaceChildren(scroll);
    if (tool==="titles" && job.stage==="all" && artifacts.length) loadAiTitleRows(job,table,titleCells);
  } else {
    output.replaceChildren(element("p","ai-empty",job?.problem ||
      (job ? statusNames[job.state] : aiBatchTools.has(tool) ? "提交后在这里查看逐项处理结果" : "等待生成")));
  }
}

async function loadAiTitleRows(job,table,cells) {
  try {
    const {rows}=await api("/api/ai/jobs/"+job.id+"/titles");
    if (!table.isConnected) return;
    for (const [index,columns] of cells.entries()) {
      if (!rows[index]) continue;
      columns.forEach((cell,column)=>{cell.textContent=rows[index][column+1] || "—";});
    }
  } catch (error) {
    if (table.isConnected) table.after(element("p","feedback",error.message+"，可尝试下载 Excel。"));
  }
}

function showAiJobs() {
  const tool=aiState.rendered;
  const scoped=aiState.jobs.filter(job=>!tool || job.tool===tool);
  const visible=scoped.filter(job=>aiState.jobFilter==="all" ||
    (aiState.jobFilter==="active" && activeJobs.has(job.state)) ||
    (aiState.jobFilter==="error" && ["partial","error"].includes(job.state)));
  label("ai-queue-count",aiState.jobs.filter(job=>activeJobs.has(job.state)).length+" 个进行中");
  const signature=JSON.stringify([tool,aiState.jobFilter,visible,scoped[0]]);
  if (signature===aiState.jobSignature) return;
  aiState.jobSignature=signature;
  renderAiOutput(tool,scoped[0]);
  byId("ai-jobs").replaceChildren(...visible.map(job=>{
    const item=element("li","ai-job");
    const top=element("div","ai-job-heading");
    const status=job.stop_requested && activeJobs.has(job.state) ? "停止后续项" : statusNames[job.state];
    const title=aiState.catalog?.tools[job.tool] || job.tool;
    top.append(element("strong","",job.stage==="all" ? title : title+" · "+aiStageNames[job.stage]),
      element("span","ai-job-status",status));
    const progress=element("progress");progress.max=job.total || 1;progress.value=job.done;
    progress.setAttribute("aria-label",job.done+" / "+job.total+" 已完成");
    item.append(top,progress,element("span","feedback","已完成 "+job.done+" / "+job.total));
    if (job.problem) item.append(element("p","feedback",job.problem));
    const actions=element("div","ai-artifacts");
    if (activeJobs.has(job.state) && !job.stop_requested) actions.append(catalogButton(
      job.state==="queued" ? "取消排队" : "完成当前项后停止",()=>stopAiJob(job)));
    if (job.artifacts.length) {
      const zip=element("a","button secondary","下载整批 ZIP");
      zip.href="/api/ai/jobs/"+job.id+"/archive";
      actions.append(zip);
    }
    if (actions.childElementCount) item.append(actions);
    if (job.entries.length || job.artifacts.length) {
      const details=element("details","ai-job-details");
      details.open=aiState.opened.has(job.id);
      details.ontoggle=()=>{if(details.isConnected) details.open ? aiState.opened.add(job.id) : aiState.opened.delete(job.id);};
      details.append(element("summary","","查看逐项状态与文件"));
      const inputs=element("ul","ai-job-entries");
      for (const entry of job.entries) {
        const line=element("li");
        line.append(element("span","",entry.label),element("span","feedback",statusNames[entry.state]+" "+entry.done+"/"+entry.total));
        if (entry.error) line.append(element("p","feedback",entry.error));
        inputs.append(line);
      }
      details.append(inputs);
      const files=element("div","ai-result-grid");
      for (const file of job.artifacts) {
        const link=element("a","ai-result",file.name);
        link.href=/\.(png|webp|jpg|gif)$/i.test(file.name) ? file.url : file.url+"?download=1";
        if (!link.href.endsWith("download=1")) {
          link.target="_blank";link.rel="noopener";
          const img=element("img");img.src=file.url;img.alt="";img.loading="lazy";
          link.prepend(img);
        }
        files.append(link);
      }
      details.append(files);
      item.append(details);
    }
    return item;
  }));
  if (!visible.length) byId("ai-jobs").append(element("li","feedback","这个视图暂无任务。"));
}

for (const button of byId("ai-job-filters").querySelectorAll("button")) button.onclick=()=>{
  aiState.jobFilter=button.value;
  for (const option of byId("ai-job-filters").querySelectorAll("button")) option.setAttribute("aria-pressed",String(button===option));
  showAiJobs();
};

async function pollAiJobs() {
  clearTimeout(aiState.jobTimer);
  if (state.view!=="ai") return;
  let again=false;
  try {
    const {jobs}=await api("/api/ai/jobs");
    aiState.jobs=jobs;
    updateAiStageJobs(jobs);
    again=jobs.some(job=>activeJobs.has(job.state));
    feedback("ai-queue-feedback","");
    showAiJobs();
  } catch (error) { feedback("ai-queue-feedback",error.message,true);again=true; }
  if (again && state.view==="ai") aiState.jobTimer=setTimeout(pollAiJobs,2500);
}

aiForm.onsubmit=event=>{
  event.preventDefault();
  const tool=aiState.selected;
  submitAi(tool==="titles" ? "optimize" : tool==="fission" ? "generate" : "all");
};

async function submitAi(stage,items=null,letter=null) {
  const tool=aiState.selected;
  if (stage!=="export" && !aiState.catalog?.configured) {
    feedback("ai-task-feedback","请管理员先在管理设置配置 AI API Key。",true);
    return;
  }
  if (tool==="t2i" && !aiForm.reportValidity()) return;
  const failed=message=>feedback("ai-task-feedback",message,true);
  if (!items) {
    items=aiState.files.filter(item=>item.selected);
    if (stage==="vision") items=items.filter(item=>!aiRowValue(item,"vision").trim());
    if (stage==="optimize") items=items.filter(item=>aiRowValue(item,"basic").trim() && !aiRowValue(item,"optimized").trim());
    if (stage==="analyze" && tool==="fission") items=items.filter(item=>!aiRowValue(item,"prompt").trim());
    if (stage==="generate" || (aiBatchTools.has(tool) && stage==="all")) items=items.filter(item=>!item.artifacts?.length);
  }
  if (tool!=="t2i" && !items.length) {
    failed({vision:"选中行已识别。可使用单行识别重跑。",optimize:"请先合成基础标题。已优化的行可单独重跑。",
      analyze:"请选中未分析的参考图。",generate:"请选中待生成的行。已完成的行可单独重跑。"}[stage] ||
      "请选择参考图或使用单行重跑。");
    return;
  }
  if (stage==="optimize" && items.some(item=>!aiRowValue(item,"basic").trim())) {
    failed("请先合成或填写基础标题。");return;
  }
  if (stage==="generate" && items.some(item=>!aiRowValue(item,"prompt").trim())) {
    failed("请先提取或填写每行的裂变提示词。");return;
  }
  if (tool==="alphabet" && stage==="all" && !aiFormValue("prompt").trim()) {
    failed("请先分析参考图或填写风格提示词。");return;
  }
  const textOnly=tool==="titles" && ["optimize","export"].includes(stage);
  if (!textOnly && items.reduce((total,item)=>total+item.file.size,0)>=32*1024**2) {
    failed("本批参考图总大小应小于 32 MB。");return;
  }
  if (aiState.submitting.has(tool) || (stage!=="export" && items.some(item=>item.pending))) {
    failed("所选行已有任务正在处理。");return;
  }
  const button=aiForm.querySelector("[type=submit]");
  aiState.submitting.add(tool);
  button.disabled=true;
  const payload=new FormData(aiForm);
  payload.set("stage",stage);
  payload.delete("images");
  if (letter) payload.set("letters",letter);
  const rows=aiStageRows(tool,items);
  if (rows.length) payload.set("rows",JSON.stringify(rows));
  if (!textOnly) for (const item of items) payload.append("images",item.file);
  try {
    const {id}=await api("/api/ai/jobs",{method:"POST",headers:{"X-NAS-CSRF":workspaceAccount.csrf || ""},body:payload});
    if (stage!=="export") items.forEach(item=>{item.pending=id;});
    aiStageJobs.set(id,{items,rows,stage,tool,previousPrompt:payload.get("prompt"),seen:new Map()});
    if (aiState.selected===tool) feedback("ai-task-feedback","已加入任务队列。");
    await pollAiJobs();
  } catch (error) {
    feedback(aiState.selected===tool ? "ai-task-feedback" : "ai-queue-feedback",error.message,true);
  } finally {
    aiState.submitting.delete(tool);
    if (aiState.selected===tool) aiForm.querySelector("[type=submit]").disabled=!aiState.catalog?.configured;
  }
}

async function loadAiSettings() {
  const [cfg,tools]=await Promise.all([api("/api/admin/ai"),readAiCatalog()]);
  displayModelStatus(cfg.model_status);
  if (cfg.model_status.running) waitForModels();
  aiSettingsForm.elements.node.replaceChildren(...cfg.nodes.map(node=>new Option(node,node)));
  aiSettingsForm.elements.node.value=cfg.node;
  aiSettingsForm.elements.token.value="";
  aiSettingsForm.elements.token.placeholder=cfg.configured ? "已配置，留空保留" : "尚未配置";
  aiSettingsForm.elements.clear.checked=false;
  const paths=byId("ai-paths");
  paths.replaceChildren();
  for(const [tool,title] of Object.entries(tools.tools)) aiField(paths,title,"path-"+tool,"input",{
    value:cfg.folders[tool],required:true,maxLength:1024
  });
  feedback("ai-archive-scope","存档根目录 "+cfg.archive+"。填写根目录下的路径，系统按日期建立子文件夹。");
  label("ai-home-archive",cfg.archive+" · 按日期存档");
}
aiSettingsForm.onsubmit=async event=>{
  event.preventDefault();
  const button=aiSettingsForm.querySelector("[type=submit]");
  button.disabled=true;
  const values=new FormData(aiSettingsForm);
  const input={node:values.get("node"),folders:Object.fromEntries([...values]
    .filter(([key])=>key.startsWith("path-")).map(([key,value])=>[key.slice(5),value]))};
  if (values.has("clear") || values.get("token").trim()) input.token=values.has("clear") ? "" : values.get("token").trim();
  try {
    await api("/api/admin/ai",{method:"POST",headers:workspaceHeaders(),body:JSON.stringify(input)});
    await loadAiSettings();
    feedback("ai-settings-feedback","AI 设置已保存。");
  } catch(error) { feedback("ai-settings-feedback",error.message,true); }
  finally { button.disabled=false; }
};
