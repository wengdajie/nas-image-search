"use strict";

const aiEditableTitleFields = ["qty","unit","product","selling_point","scene","traffic","audience","longtail"];
const aiStageNames = {vision:"批量识别",optimize:"批量优化",export:"导出 Excel",
  analyze:"批量提取提示词",generate:"批量生成",all:"生成"};
const aiStageJobs = new Map();
const aiTitleSuggestions = {
  product:["Cigarette Case","Card Holder","Watch Box","Jewelry Organizer","Gift Box","Phone Case"],
  longtail:["Fashion Luxury Portable Dustproof","High Quality Durable Protective","Cute Cartoon Gift for Men Women"]
};

function aiTitleWords(key) {
  const setting="nas-ai-title-words-"+workspaceAccount.user+"-"+key;
  try {
    const saved=JSON.parse(localStorage.getItem(setting) || "[]");
    if (Array.isArray(saved)) return [...aiTitleSuggestions[key],...saved];
  } catch (_) { /* The built-in terms remain available when storage is disabled. */ }
  return aiTitleSuggestions[key];
}

function aiTitleWordFields() {
  for (const key of ["product","longtail"]) {
    const field=aiForm.elements.namedItem(key);
    field.setAttribute("list","ai-title-list-"+key);
    const list=element("datalist");
    list.id="ai-title-list-"+key;
    const fill=()=>list.replaceChildren(...aiTitleWords(key).map(word=>new Option("",word)));
    fill();
    const save=catalogButton("保存常用词",()=>{
      const word=field.value.trim();
      if (!word) { feedback("ai-task-feedback","请先输入要保存的词。",true);return; }
      const custom=aiTitleWords(key).slice(aiTitleSuggestions[key].length);
      if (!aiTitleWords(key).includes(word)) {
        try {
          localStorage.setItem("nas-ai-title-words-"+workspaceAccount.user+"-"+key,JSON.stringify([...custom,word].slice(-100)));
        } catch (_) { feedback("ai-task-feedback","此浏览器无法保存常用词。",true);return; }
      }
      fill();
      feedback("ai-task-feedback","已保存常用词。");
    });
    field.closest("label").after(list,save);
  }
}

function aiRowColumns(tool,cfg) {
  if (tool==="titles") return Object.entries(cfg.title_fields);
  if (tool==="fission") return [["chat_model","识图模型"],["prompt","分析提示词"],["count","数量"],["mode","裂变方式"],
    ["draw_model","绘图模型"],["ratio","画幅"],["image_size","分辨率"],["transparent","透明背景"],["use_reference","带参考图"]];
  if (tool==="pattern") return [["extraction","提取方式"],["prompt","提取提示词"],["transparent","透明背景"]];
  return [["prompt","线稿提示词"]];
}

function aiFormValue(key) {
  const field=aiForm.elements.namedItem(key);
  if (field?.type==="checkbox") return field.checked ? "yes" : "";
  return field?.value || "";
}

function aiRowValue(item,key) {
  const cfg=aiState.catalog;
  if (key==="prompt" && aiState.selected==="pattern") {
    return item.values[key] ?? cfg.prompts.pattern[aiRowValue(item,"extraction")] ?? "";
  }
  return item.values[key] ?? aiFormValue(key);
}

function aiTitleText(item) {
  const get=key=>aiRowValue(item,key).trim();
  return [[get("qty"),get("unit")].filter(Boolean).join(" "),...["product","selling_point","vision","scene","traffic","audience","longtail"].map(get)]
    .filter(Boolean).join(" ");
}

function aiWriteValue(item,key,value) {
  item.values[key]=value;
  const field=byId("ai-row-"+item.id)?.querySelector('[data-key="'+key+'"]');
  if (field?.type==="checkbox") field.checked=value==="yes";
  else if (field) field.value=value;
}

function aiTitleUpdate(item,key,value) {
  aiWriteValue(item,key,value);
  if (aiEditableTitleFields.includes(key) || key==="vision") aiWriteValue(item,"basic",aiTitleText(item));
  if (key!=="optimized") aiWriteValue(item,"optimized","");
}

function aiTitleFill(firstValue=false,key=null) {
  const targets=aiState.files.filter(item=>item.selected);
  if (!targets.length) {
    feedback("ai-task-feedback","请先选中要填充的行。",true);
    return;
  }
  const keys=key ? [key] : aiEditableTitleFields;
  const source=aiState.files[0];
  const append=!firstValue && aiFormValue("fill_mode")==="append";
  let count=0;
  for (const name of keys) {
    const value=(firstValue ? aiRowValue(source,name) : aiFormValue(name)).trim();
    if (!value) continue;
    for (const item of targets) {
      const old=aiRowValue(item,name).trim();
      const words=old.split(/[,，]/).map(word=>word.trim());
      const text=append && !["qty","unit"].includes(name) && old ? (words.includes(value) ? old : old+", "+value) : value;
      if (item.values[name]!==text) {
        aiTitleUpdate(item,name,text);
        count++;
      }
    }
  }
  feedback("ai-task-feedback",count ? "已填充 "+targets.length+" 行。" : "请输入要填充的内容。");
}

function aiBatchRowTable(tool) {
  const cfg=aiState.catalog;
  const columns=aiRowColumns(tool,cfg);
  const headings=["序号","原图",...columns.map(([,title])=>title),
    tool==="titles" ? "状态" : "生成结果","操作"];
  const table=aiTable(headings);
  table.classList.add("ai-edit-table");
  table.querySelector("tbody").id="ai-upload-list";
  if (tool==="titles") {
    columns.forEach(([key,title],i)=>{
      if (!aiEditableTitleFields.includes(key)) return;
      const button=catalogButton("向下填充",()=>aiTitleFill(true,key));
      button.setAttribute("aria-label","用首行"+title+"填充选中行");
      table.tHead.rows[0].cells[i+2].append(button);
    });
  }
  const scroller=element("div","ai-table-scroll");
  scroller.tabIndex=0;
  scroller.setAttribute("role","region");
  scroller.setAttribute("aria-label",cfg.tools[tool]+"任务表");
  scroller.append(table);
  byId("ai-upload-table").replaceChildren(scroller,element("p","ai-empty","导入参考图后开始批量处理"));
}

function aiRowInput(item,key,title,tool) {
  const cfg=aiState.catalog;
  const choices={chat_model:cfg.chat,draw_model:cfg.draw,ratio:cfg.ratios,mode:cfg.fission,extraction:cfg.patterns,
    image_size:cfg.model_metadata[aiRowValue(item,"draw_model")]?.sizes || ["1K"]};
  const area=["prompt","vision","basic","optimized"].includes(key);
  const field=element(choices[key] ? "select" : area ? "textarea" : "input");
  field.setAttribute("aria-label",item.file.name+" "+title);
  field.dataset.key=key;
  let value=aiRowValue(item,key);
  if (choices[key]) {
    field.dataset.model=key.endsWith("_model") ? key : "";
    setAiOptions(field,choices[key],value);
  } else if (["transparent","use_reference"].includes(key)) {
    field.type="checkbox";
    field.checked=value==="yes";
  } else {
    if (key==="count") {
      field.type="number";
      field.min=1;
      field.max=20;
    }
    if (area) field.rows=key==="prompt" ? 5 : 3;
    field.maxLength=area ? 30000 : 1000;
    field.value=value;
    if (tool==="titles" && key in aiTitleSuggestions) field.setAttribute("list","ai-title-list-"+key);
  }
  const apply=()=>{
    value=field.type==="checkbox" ? (field.checked ? "yes" : "") : field.value;
    if (tool==="titles") {
      aiTitleUpdate(item,key,value);
      return;
    }
    aiWriteValue(item,key,value);
    if (key==="extraction") aiWriteValue(item,"prompt",cfg.prompts.pattern[value]);
    if (key==="draw_model") {
      const size=byId("ai-row-"+item.id).querySelector('[data-key="image_size"]');
      setAiOptions(size,cfg.model_metadata[value]?.sizes || ["1K"],size.value);
      aiWriteValue(item,"image_size",size.value);
    }
  };
  field.addEventListener(choices[key] || field.type==="checkbox" ? "change" : "input",apply);
  return field;
}

function aiPaintRow(item) {
  const row=byId("ai-row-"+item.id);
  if (!row) return;
  const result=row.querySelector(".ai-row-live");
  result.replaceChildren();
  if (item.status) result.append(element("p","feedback",item.status));
  for (const file of item.artifacts || []) {
    result.append(aiPreview(file),aiDownload(file,"下载"));
  }
  if (!result.hasChildNodes()) result.append(element("span","feedback",item.selected ? "待处理" : "未选中"));
}

function aiBuildRow(row,item,index,original,remove) {
  const tool=aiState.selected;
  row.id="ai-row-"+item.id;
  const controls=element("div","ai-inline ai-row-controls");
  if (tool==="titles") {
    controls.append(catalogButton("识别",()=>submitAi("vision",[item])),
      catalogButton("优化",()=>submitAi("optimize",[item])));
  } else {
    if (tool==="fission") controls.append(catalogButton("分析",()=>submitAi("analyze",[item])));
    controls.append(catalogButton("重跑",()=>submitAi(tool==="fission" ? "generate" : "all",[item])));
  }
  controls.append(remove);
  const live=element("div","ai-row-live ai-row-results");
  const cells=aiRowColumns(tool,aiState.catalog).map(([key,title])=>aiRowInput(item,key,title,tool));
  row.append(...[String(index+1),original,...cells,live,controls].map(aiCell));
}

function aiPromptSettings(container,tool) {
  const cfg=aiState.catalog;
  const details=element("details","ai-prompt-settings");
  details.append(element("summary","","自定义内置提示词"));
  if (tool==="titles") {
    aiField(details,"识别提示词","vision_prompt","textarea",{rows:4,value:cfg.prompts.vision,maxLength:30000});
    aiField(details,"优化提示词","optimize_prompt","textarea",{rows:5,value:cfg.prompts.optimize,maxLength:30000});
  } else {
    aiField(details,"分析指令","analysis_prompt","textarea",{rows:5,value:cfg.prompts[tool],maxLength:30000});
  }
  container.append(details);
}

function aiBuildStages(tool) {
  const actions=byId("ai-stage-actions");
  actions.replaceChildren();
  const end=byId("ai-stage-end");
  end.replaceChildren();
  const add=(title,run)=>actions.append(catalogButton(title,run));
  if (tool==="titles") {
    add("2. 批量识别",()=>submitAi("vision"));
    add("3. 重新合成标题",()=>{
      for (const item of aiState.files.filter(row=>row.selected)) {
        const text=aiTitleText(item);
        if (text!==aiRowValue(item,"basic")) aiTitleUpdate(item,"basic",text);
      }
      feedback("ai-task-feedback","已重新合成选中行。");
    });
    end.append(catalogButton("5. 导出 Excel",()=>submitAi("export")));
  }
  if (tool==="fission") add("1. 批量提取提示词",()=>submitAi("analyze"));
  if (tool==="alphabet") add("开始 AI 风格分析",()=>submitAi("analyze"));
  if (tool==="lineart") add("批量修改提示词",()=>{
    const prompt=aiFormValue("prompt").trim();
    if (!prompt) { feedback("ai-task-feedback","请先填写提示词。",true);return; }
    const items=aiState.files.filter(item=>item.selected);
    items.forEach(item=>aiWriteValue(item,"prompt",prompt));
    feedback("ai-task-feedback",items.length ? "已更新选中行提示词。" : "提示词将用于新导入的图片。");
  });
  if (tool==="pattern" || tool==="fission") add("将全局设置应用到选中行",()=>{
    const keys=tool==="pattern" ? ["extraction","transparent"] :
      ["count","mode","chat_model","draw_model","ratio","image_size","transparent","use_reference"];
    aiState.files.filter(item=>item.selected).forEach(item=>{
      keys.forEach(key=>{item.values[key]=aiFormValue(key);});
      if (tool==="pattern") item.values.prompt=aiState.catalog.prompts.pattern[item.values.extraction];
    });
    refreshAiUploads();
  });
}

function aiStageRows(tool,items) {
  if (!aiBatchTools.has(tool)) return [];
  const keys=aiRowColumns(tool,aiState.catalog).map(([key])=>key);
  return items.map(item=>Object.fromEntries([["name",item.file.name],...keys.map(key=>{
    const active=aiRowValue(item,key);
    const field=byId("ai-row-"+item.id)?.querySelector('[data-key="'+key+'"]');
    return [key,field?.tagName==="SELECT" ? field.value : active];
  })]));
}

function updateAiStageJobs(jobs) {
  for (const job of jobs) {
    const task=aiStageJobs.get(job.id);
    if (!task) continue;
    const {items,stage,tool,seen}=task;
    for (const entry of job.entries) {
      const item=items[tool==="alphabet" ? 0 : entry.position];
      if (!item) continue;
      const prefix=tool==="alphabet" ? entry.label+"-" : String(entry.position+1).padStart(2,"0")+"-";
      const files=job.artifacts.filter(file=>file.name.startsWith(prefix));
      const state=JSON.stringify([entry.state,entry.done,entry.values,files]);
      if (seen.get(entry.position)===state) continue;
      seen.set(entry.position,state);
      if ((aiBatchTools.has(tool) || stage==="analyze") && !activeJobs.has(entry.state) && item.pending===job.id) {
        item.pending=null;
      }
      const complete=entry.state==="done";
      if (aiBatchTools.has(tool) && stage!=="export") {
        item.status=entry.error || statusNames[entry.state]+" · "+entry.done+"/"+entry.total;
        if (complete && stage==="vision" && (item.values.vision || "")===task.rows[entry.position].vision) {
          if (entry.values.vision) aiTitleUpdate(item,"vision",entry.values.vision);
        }
        if (complete && stage==="optimize" && item.values.basic===task.rows[entry.position].basic) {
          aiWriteValue(item,"optimized",entry.values.optimized || "");
        }
        if (complete && stage==="analyze" && (item.values.prompt || "")===task.rows[entry.position].prompt) {
          aiWriteValue(item,"prompt",entry.values.prompt || "");
        }
        if (files.length) item.artifacts=files;
        aiPaintRow(item);
      }
      if (tool==="alphabet" && stage==="all" && files.length) {
        item.letters ??= {};
        item.letters[entry.label]=files[0];
      }
      if (tool==="alphabet" && stage==="analyze" && complete) {
        const prompt=entry.values.prompt;
        if (aiState.rendered==="alphabet" && aiState.files.includes(item)) {
          if (aiForm.elements.prompt.value===task.previousPrompt) aiForm.elements.prompt.value=prompt;
        } else {
          const draft=aiState.drafts.get("alphabet");
          if (draft?.files.includes(item) && draft.values.prompt===task.previousPrompt) draft.values.prompt=prompt;
        }
      }
    }
    if (!activeJobs.has(job.state)) {
      for (const item of items) {
        if (item.pending===job.id) item.pending=null;
      }
      if (stage==="export" && job.artifacts.length && aiState.rendered==="titles") {
        aiDownload(job.artifacts[0],"导出 Excel").click();
      }
      aiStageJobs.delete(job.id);
    }
  }
}
