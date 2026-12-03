"use strict";

const aiForm = byId("ai-submit");
const aiSettingsForm = byId("ai-settings-form");
const aiState = {
  catalog: null, selected: "t2i", rendered: null, files: [], previews: [], drafts: new Map(),
  jobs: [], jobFilter: "all", jobSignature: "", jobTimer: 0, modelTimer: 0, opened: new Set(), submitting: new Set()
};
const aiDescriptions = {
  t2i:"提示词与参考图生成", titles:"识别关键词、优化标题并导出 XLSX",
  fission:"图案分析与多种变体", alphabet:"参考图风格与 A–Z 字母",
  pattern:"从产品图重建平面印花", lineart:"生成纯白背景黑白线稿"
};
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
  byId("ai-model-sync").hidden = workspaceAccount.role !== "admin";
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
  aiState.drafts.set(aiState.rendered,{values,files:aiState.files.map(item=>({...item}))});
}

function aiLimit() {
  return aiState.selected==="t2i" ? 8 : aiState.selected==="alphabet" ? 1 : 24;
}

function refreshAiUploads() {
  for (const url of aiState.previews) URL.revokeObjectURL(url);
  aiState.previews = [];
  const list = byId("ai-upload-list");
  const selected = aiState.files.filter(item=>item.selected).length;
  label("ai-upload-count", selected+" / "+aiState.files.length+" 已选");
  byId("ai-upload-actions").hidden = !aiState.files.length;
  list.replaceChildren(...aiState.files.map((item,index)=>{
    const row = element("li","ai-upload");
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
    row.append(thumb,labelNode,remove);
    return row;
  }));
  refreshAiSubmitCount();
}

function refreshAiSubmitCount() {
  const count=aiState.files.filter(item=>item.selected).length;
  label("ai-upload-count",count+" / "+aiState.files.length+" 已选");
  aiForm.querySelector("[type=submit]").textContent=count ? "提交 "+count+" 张参考图" : "提交 AI 任务";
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
      aiState.files.push({file,selected:true});
    }
  }
  if (selected.length>aiLimit() || aiState.files.length===aiLimit()) {
    feedback("ai-task-feedback","此功能一批可选择 "+aiLimit()+" 张参考图。");
  }
  refreshAiUploads();
}

function buildAiUploads(fields,tool) {
  const uploader=element("section","ai-drop");
  uploader.id="ai-uploader";
  const input=aiField(uploader,tool==="t2i" ? "参考图（可选）" : "参考图","images","input",{
    type:"file",accept:".jpg,.jpeg,.png,.webp,.gif,.tif,.tiff,.bmp",multiple:tool!=="alphabet"
  });
  input.onchange=()=>{addAiFiles(input.files);input.value="";};
  const bar=element("div","ai-upload-actions");
  bar.id="ai-upload-actions";
  const count=element("span","feedback"); count.id="ai-upload-count";
  bar.append(count,catalogButton("全选",()=>{aiState.files.forEach(item=>item.selected=true);refreshAiUploads();}),
    catalogButton("反选",()=>{aiState.files.forEach(item=>item.selected=!item.selected);refreshAiUploads();}),
    catalogButton("清空",()=>{aiState.files=[];refreshAiUploads();}));
  const list=element("ul","ai-upload-list"); list.id="ai-upload-list";
  uploader.append(element("p","feedback","可拖入图片，每批最多 "+aiLimit()+" 张，提交上限 32 MB。"),bar,list);
  uploader.ondragover=event=>{event.preventDefault();uploader.classList.add("is-dragging");};
  uploader.ondragleave=event=>{if(!uploader.contains(event.relatedTarget)) uploader.classList.remove("is-dragging");};
  uploader.ondrop=event=>{event.preventDefault();uploader.classList.remove("is-dragging");addAiFiles(event.dataTransfer.files);};
  fields.append(uploader);
}

function showAiTool(tool) {
  saveAiDraft();
  aiState.selected = tool;
  aiState.rendered = tool;
  const cfg = aiState.catalog;
  const draft = aiState.drafts.get(tool);
  aiState.files = draft?.files || [];
  for (const button of byId("ai-tools").children) button.setAttribute("aria-pressed",String(button.value===tool));
  label("ai-current-tool",cfg.tools[tool]);
  label("ai-current-description",aiDescriptions[tool]);
  const fields = byId("ai-fields");
  fields.replaceChildren();
  aiForm.elements.tool.value = tool;
  buildAiUploads(fields,tool);
  if (tool==="t2i") {
    const text=aiField(fields,"提示词","prompt","textarea",{rows:5,required:true,maxLength:30000});
    const presets=aiSelect(fields,"内置提示词","preset",Object.fromEntries([["","选择预设"],...cfg.presets.map((item,index)=>[String(index),item.title])]));
    presets.onchange=()=>{if(presets.value!=="") text.value=cfg.presets[Number(presets.value)].text;};
  }
  if (tool!=="titles") {
    const model=aiSelect(fields,"绘图模型","draw_model",cfg.draw);
    model.onchange=updateAiSizes;
    aiSelect(fields,"画幅","ratio",cfg.ratios,tool==="lineart" ? "auto" : "1:1");
    if (["t2i","fission"].includes(tool)) aiSelect(fields,"分辨率","image_size",cfg.model_metadata[model.value]?.sizes || ["1K"]);
    if (tool!=="lineart") aiField(fields,"透明背景","transparent","input",{type:"checkbox",value:"yes"});
  }
  if (["titles","fission","alphabet"].includes(tool)) aiSelect(fields,"识图模型","chat_model",cfg.chat);
  if (tool==="titles") {
    aiSelect(fields,"销售平台","platform",cfg.platforms);
    for (const [key,title] of Object.entries({product:"产品名称",selling_point:"卖点",qty:"数量",scene:"场景",
      traffic:"流量词",audience:"受众",longtail:"长尾词"})) aiField(fields,title,key,"input",{maxLength:240});
  }
  if (tool==="fission") {
    aiSelect(fields,"裂变方式","mode",cfg.fission);
    aiField(fields,"每张生成数量","count","input",{type:"number",min:"1",max:"8",value:"1"});
  }
  if (tool==="alphabet") {
    aiField(fields,"字母","letters","input",{value:"ABCDEFGHIJKLMNOPQRSTUVWXYZ",required:true,maxLength:52});
    aiSelect(fields,"渲染方式","style",{flat:"平面",line:"线稿",dimensional:"立体"});
  }
  if (tool==="pattern") aiSelect(fields,"图案提取方式","extraction",cfg.patterns);
  if (["alphabet","fission","lineart","pattern"].includes(tool)) {
    aiField(fields,"自定义提示词（可选）","prompt","textarea",{rows:3,maxLength:30000,
      placeholder:"留空沿用此工作流的内置提示词"});
  }
  for (const [name,value] of Object.entries(draft?.values || {})) {
    const field=aiForm.elements.namedItem(name);
    if (field?.type==="checkbox") field.checked=value;
    else if (field?.tagName==="SELECT") {
      if ([...field.options].some(option=>option.value===value)) field.value=value;
    } else if (field) field.value=value;
  }
  updateAiSizes();
  byId("ai-editor").hidden=false;
  aiForm.querySelector("[type=submit]").disabled=!cfg.configured || aiState.submitting.has(tool);
  feedback("ai-task-feedback","");
  refreshAiUploads();
}

async function loadAiWorkflows() {
  try {
    const cfg=await readAiCatalog();
    feedback("ai-config-state",cfg.configured ? "任务结果按日期自动存档。" : "等待管理员配置 API Key。");
    byId("ai-tools").replaceChildren(...Object.entries(cfg.tools).map(([tool,title])=>{
      const button=element("button","ai-tool");
      button.type="button";
      button.value=tool;
      button.append(element("strong","",title),element("span","",aiDescriptions[tool]));
      button.onclick=()=>showAiTool(tool);
      return button;
    }));
    showAiTool(aiState.selected);
    if (cfg.model_status.running) waitForModels();
  } catch (error) { feedback("ai-config-state",error.message,true); }
  pollAiJobs();
}

async function stopAiJob(job) {
  try {
    await api("/api/ai/jobs/"+job.id+"/stop",{method:"POST",headers:workspaceHeaders()});
    await pollAiJobs();
  } catch (error) { feedback("ai-task-feedback",error.message,true); }
}

function showAiJobs(force=false) {
  const visible=aiState.jobs.filter(job=>aiState.jobFilter==="all" ||
    (aiState.jobFilter==="active" && activeJobs.has(job.state)) ||
    (aiState.jobFilter==="error" && ["partial","error"].includes(job.state)));
  label("ai-queue-count",aiState.jobs.filter(job=>activeJobs.has(job.state)).length+" 个进行中");
  const signature=JSON.stringify([aiState.jobFilter,visible]);
  if (!force && signature===aiState.jobSignature) return;
  aiState.jobSignature=signature;
  byId("ai-jobs").replaceChildren(...visible.map(job=>{
    const item=element("li","ai-job");
    const top=element("div","ai-job-heading");
    const status=job.stop_requested && activeJobs.has(job.state) ? "停止后续项" : statusNames[job.state];
    top.append(element("strong","",aiState.catalog?.tools[job.tool] || job.tool),element("span","ai-job-status",status));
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
    again=jobs.some(job=>activeJobs.has(job.state));
    showAiJobs();
  } catch (error) { feedback("ai-task-feedback",error.message,true);again=true; }
  if (again && state.view==="ai") aiState.jobTimer=setTimeout(pollAiJobs,2500);
}

aiForm.onsubmit=async event=>{
  event.preventDefault();
  const tool=aiState.selected;
  const files=aiState.files.filter(item=>item.selected);
  if (tool!=="t2i" && !files.length) {
    feedback("ai-task-feedback","请至少选择一张参考图。",true);
    return;
  }
  if (files.reduce((total,item)=>total+item.file.size,0)>=32*1024**2) {
    feedback("ai-task-feedback","本批参考图总大小应小于 32 MB。",true);
    return;
  }
  const button=aiForm.querySelector("[type=submit]");
  if (button.disabled || aiState.submitting.has(tool)) return;
  aiState.submitting.add(tool);
  button.disabled=true;
  const payload=new FormData(aiForm);
  payload.delete("images");
  for (const item of files) payload.append("images",item.file);
  try {
    await api("/api/ai/jobs",{method:"POST",headers:{"X-NAS-CSRF":workspaceAccount.csrf || ""},body:payload});
    feedback("ai-task-feedback","已加入任务队列。");
    await pollAiJobs();
  } catch (error) { feedback("ai-task-feedback",error.message,true); }
  finally {
    aiState.submitting.delete(tool);
    if (aiState.selected===tool) aiForm.querySelector("[type=submit]").disabled=!aiState.catalog?.configured;
  }
};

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
