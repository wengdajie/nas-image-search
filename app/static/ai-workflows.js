"use strict";

const aiForm = byId("ai-submit");
const aiSettingsForm = byId("ai-settings-form");
const aiState = {catalog:null, selected:"t2i", jobTimer:0};
const aiDescriptions = {
  t2i:"提示词与参考图生成",
  titles:"识别关键词、优化标题并导出 XLSX",
  fission:"图案分析与多种变体",
  alphabet:"参考图风格与 A–Z 字母",
  pattern:"从产品图重建平面印花",
  lineart:"生成纯白背景黑白线稿"
};

function aiField(container,title,name,kind,settings={}) {
  const labelNode = element("label","",title);
  const field = element(kind);
  field.name = name;
  Object.assign(field,settings);
  labelNode.append(field);
  container.append(labelNode);
  return field;
}

function aiSelect(container,title,name,values,defaultValue) {
  const field = aiField(container,title,name,"select");
  const choices = Array.isArray(values) ? values.map(value=>[value,value]) : Object.entries(values);
  field.append(...choices.map(([value,text])=>new Option(text,value)));
  if (defaultValue) field.value = defaultValue;
  return field;
}

function showAiTool(tool) {
  aiState.selected = tool;
  const cfg = aiState.catalog;
  for (const button of byId("ai-tools").children) button.setAttribute("aria-pressed",String(button.value===tool));
  label("ai-current-tool",cfg.tools[tool]);
  const fields = byId("ai-fields");
  fields.replaceChildren();
  aiForm.elements.tool.value = tool;
  const image = aiField(fields,tool==="t2i" ? "参考图（可选）" : "参考图","images","input",{
    type:"file", accept:".jpg,.jpeg,.png,.webp,.gif,.tif,.tiff,.bmp",multiple:tool!=="alphabet",required:tool!=="t2i"
  });
  image.setAttribute("aria-describedby","ai-config-state");
  const text = tool === "t2i" ? aiField(fields,"提示词","prompt","textarea",{rows:5,required:true,maxLength:30000}) : null;
  if (text) {
    const presets = aiSelect(fields,"内置提示词","preset",Object.fromEntries([["","选择预设"],...cfg.presets.map((item,index)=>[String(index),item.title])]));
    presets.onchange = () => { if (presets.value!=="") text.value = cfg.presets[Number(presets.value)].text; };
  }
  if (tool!=="titles") {
    aiSelect(fields,"绘图模型","draw_model",cfg.draw);
    aiSelect(fields,"画幅","ratio",cfg.ratios,tool==="lineart" ? "auto" : "1:1");
    if (["t2i","fission"].includes(tool)) aiSelect(fields,"分辨率","image_size",["1K","2K","4K"]);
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
    aiField(fields,"自行填写图案提示词（可选）","prompt","textarea",{rows:3,maxLength:30000});
  }
  if (tool==="alphabet") {
    aiField(fields,"字母","letters","input",{value:"ABCDEFGHIJKLMNOPQRSTUVWXYZ",required:true,maxLength:52});
    aiSelect(fields,"渲染方式","style",{flat:"平面",line:"线稿",dimensional:"立体"});
    aiField(fields,"手动指定风格（可选）","prompt","textarea",{rows:3,maxLength:30000});
  }
  if (tool==="pattern") aiSelect(fields,"图案提取方式","extraction",cfg.patterns);
  if (tool==="lineart" || tool==="pattern") {
    aiField(fields,"自定义提示词（可选）","prompt","textarea",{rows:3,maxLength:30000,
      placeholder:"留空沿用内置提示词"});
  }
  byId("ai-editor").hidden = false;
  aiForm.querySelector("[type=submit]").disabled = !cfg.configured;
  feedback("ai-task-feedback","");
}

async function loadAiWorkflows() {
  try {
    aiState.catalog = await api("/api/ai/workflows");
    const cfg = aiState.catalog;
    feedback("ai-config-state",cfg.configured ? "结果按日期自动存档。" : "等待管理员配置 API Key。");
    byId("ai-tools").replaceChildren(...Object.entries(cfg.tools).map(([tool,title])=>{
      const button=element("button","ai-tool");
      button.type="button";
      button.value=tool;
      button.append(element("strong","",title),element("span","",aiDescriptions[tool]));
      button.onclick=()=>showAiTool(tool);
      return button;
    }));
    showAiTool(aiState.selected);
  } catch (error) { feedback("ai-config-state",error.message,true); }
  pollAiJobs();
}

async function pollAiJobs() {
  clearTimeout(aiState.jobTimer);
  if (state.view!=="ai") return;
  let again = false;
  try {
    const {jobs} = await api("/api/ai/jobs");
    again = jobs.some(job=>job.state==="queued" || job.state==="running");
    const states = {queued:"排队中",running:"运行中",done:"已存档",error:"未完成"};
    byId("ai-jobs").replaceChildren(...jobs.map(job=>{
      const item = element("li","ai-job");
      item.append(element("strong","",aiState.catalog?.tools[job.tool] || job.tool),
        element("span","feedback",states[job.state]+" · "+job.done+"/"+job.total));
      if (job.problem) item.append(element("p","feedback",job.problem));
      const files = element("div","ai-artifacts");
      for (const file of job.artifacts) {
        const link = element("a","button secondary",file.name);
        link.href = file.url+"?download=1";
        files.append(link);
      }
      item.append(files);
      return item;
    }));
    if (!jobs.length) byId("ai-jobs").append(element("li","feedback","提交任务后，进度和输出会显示在此处。"));
  } catch (error) { feedback("ai-task-feedback",error.message,true); again=true; }
  if (again && state.view==="ai") aiState.jobTimer=setTimeout(pollAiJobs,2500);
}

aiForm.onsubmit = async event => {
  event.preventDefault();
  const button=aiForm.querySelector("[type=submit]");
  button.disabled=true;
  try {
    await api("/api/ai/jobs",{method:"POST",headers:{"X-NAS-CSRF":workspaceAccount.csrf || ""},body:new FormData(aiForm)});
    feedback("ai-task-feedback","已加入任务队列。");
    await pollAiJobs();
  } catch (error) { feedback("ai-task-feedback",error.message,true); }
  finally { button.disabled=!aiState.catalog?.configured; }
};

async function loadAiSettings() {
  const [cfg,tools] = await Promise.all([api("/api/admin/ai"),api("/api/ai/workflows")]);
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
