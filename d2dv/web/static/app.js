"use strict";
const $ = id => document.getElementById(id);
const esc = x => String(x ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const tag = x => '<span class="tag '+esc(x)+'">'+esc(String(x).replaceAll("_"," "))+'</span>';
const pct = x => x == null ? "—" : Number(x).toFixed(1)+"%";
const amount = x => x == null ? "—" : String(x);
const showValue = x => x == null ? "—" : typeof x === "object" ? JSON.stringify(x) : String(x);
const short = id => id.slice(0,8);
const date = n => new Date(n*1000).toLocaleString("en-GB");
let bid = localStorage.getItem("batch") || "", page = "new", sub = "summary", mode = "upload";
let reviewFilter = "all";
let generation = 0, selectedStudy = "", detail, summary, marks, reviewRows = [], selectedRow, historyData;
let excluded = new Set(), manifestData, medium = false, manifestApproved = false;
const cursors = {}, redraw = {};
function notice(msg="") { $("notice").textContent = msg; $("notice").hidden = !msg; }
async function api(path, options={}) {
  const r = await fetch(path, options);
  if (!r.ok) { const d = await r.json().catch(()=>({})); throw Error(typeof d.detail==="string" ? d.detail : "Request failed ("+r.status+")."); }
  return r.json();
}
const base = () => "/api/batches/"+bid;
const send = (path,data) => api(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
function reportError(e) { notice(e.message); }
function go(tab,id=bid,view=sub) {
  const hash = "#"+tab+(id && ["batch","manifest"].includes(tab) ? "/"+id : "")+(tab==="batch" ? "/"+view : "");
  if (location.hash === hash) route(); else location.hash=hash;
}
function table(key,headers,rows,render) {
  return paginate(key, rows, 40, (slice, offset) => '<div class="tables"><table><thead><tr>'+headers.map(h=>"<th>"+esc(h)+"</th>").join("")+
    "</tr></thead><tbody>"+slice.map((r,i)=>"<tr>"+render(r,i+offset).map(v=>"<td>"+v+"</td>").join("")+"</tr>").join("")+"</tbody></table></div>");
}
function paginate(key,rows,size,layout) {
  const n=rows.length, max=Math.max(0,Math.ceil(n/size)-1), at=Math.min(cursors[key]||0,max);
  cursors[key]=at;
  return layout(rows.slice(at*size,(at+1)*size),at*size)+(n===0?'<p class="empty">No entries.</p>':"")+
    (max?'<div class="pagination"><button data-step="-1" data-table="'+key+'" '+(at===0?"disabled":"")+'>Previous</button><small>Page '+(at+1)+' of '+(max+1)+'</small><button data-step="1" data-table="'+key+'" '+(at===max?"disabled":"")+'>Next</button></div>':"");
}
function card(title,body) {return '<article><div class="line"><h2>'+esc(title)+'</h2></div>'+body+"</article>";}
function metrics(items) {return '<div class="metrics">'+items.map(([k,v])=>'<div class="metric"><small>'+esc(k)+'</small><strong class="value">'+esc(v)+'</strong></div>').join("")+"</div>";}
const link = (url,text) => '<a href="'+esc(url)+'">'+esc(text)+'</a>';
function folderPaths() {
  return $("folders").value.split(/\r?\n/).map(line=>line.trim().replace(/^"(.*)"$/, "$1")).filter(Boolean);
}
const methods = {
  upload: {input:"files"}, zip: {input:"archives"}, folder: {input:"folders"},
  network: {input:"folders", help:"Paste a shared folder path beginning with two backslashes. The Windows account running the validator needs read access."}
};
function selectedUploads() {
  return Array.from($(mode === "zip" ? "archives" : "files").files);
}
function updatePreview() {
  const folders = methods[mode].input === "folders";
  const sources = folders ? folderPaths() : selectedUploads().map(file=>file.name);
  $("sourceLabel").textContent = $("sourceMethod").selectedOptions[0].textContent;
  const preview = $("sourcePreview");
  preview.replaceChildren();
  if (!sources.length) {
    preview.textContent = folders ? "No folders entered" : "No files selected";
  } else {
    for (const name of sources.slice(0,3)) {
      const line = document.createElement("span");
      line.textContent = folders ? name.split(/[\\/]/).filter(Boolean).pop() || name : name;
      line.title = name;
      preview.append(line);
    }
    if (sources.length>3) preview.append("+"+(sources.length-3)+" more");
  }
  const schema = $("schema").files[0];
  $("schemaPreview").textContent = schema?.name || "No schema selected";
  $("schemaName").textContent = schema?.name || "No file attached";
  $("schemaAction").textContent = schema ? "Replace file" : "Attach file";
}
function sourceMode(v) {
  if (mode !== v) $(methods[mode].input).value = "";
  mode=v;
  const {input, help} = methods[v];
  for(const [field,panel] of Object.entries({files:"uploadPanel", archives:"zipPanel", folders:"folderPanel"})) {
    $(field).setCustomValidity("");
    $(field).required = field === input;
    $(panel).hidden = field !== input;
  }
  $("sourceInstructions").textContent=help || "";
  $("sourceInstructions").hidden=!help;
  $("folderHelp").hidden=v==="network";
  $("folders").placeholder=v==="network" ? String.raw`\\server\share\Studies` : String.raw`C:\Studies\January`;
  updatePreview();
}
$("sourceMethod").onchange=e=>sourceMode(e.target.value);
$("files").onchange=$("archives").onchange=$("schema").onchange=$("folders").oninput=updatePreview;
sourceMode("upload");
api("/api/workspace").then(workspace=>{
  $("storageNotice").hidden = !workspace.temporary_storage;
  $("workspaceName").textContent = workspace.server_folders ? "Local workspace" : "Remote test workspace";
  if (workspace.server_folders) {
    $("sourceMethod").add(new Option("Local or synced folders", "folder"));
    $("sourceMethod").add(new Option("Network share (UNC)", "network"));
  }
}).catch(reportError);
const missingInput = {
  files: "Choose study files.", archives: "Choose a ZIP archive.", folders: "Enter a folder path.",
  schema: "Choose the extraction schema or prompt.", reviewer: "Enter your reviewer name."
};
document.addEventListener("invalid", event=>{
  const input=event.target;
  if(input.validity.valueMissing && missingInput[input.id]) input.setCustomValidity(missingInput[input.id]);
}, true);
for(const eventName of ["input","change"]) {
  document.addEventListener(eventName, event=>{
    if(Object.hasOwn(missingInput,event.target.id)) event.target.setCustomValidity("");
  });
}
async function upload(file) {
  return (await api("/api/uploads?name="+encodeURIComponent(file.name),{method:"PUT",body:file})).upload;
}
$("create").onsubmit=async e=>{
  e.preventDefault(); notice(); const btn=$("createBtn");
  try {
    const input=methods[mode].input;
    const folders=input==="folders" ? folderPaths() : [];
    const files=["files","archives"].includes(input) ? selectedUploads() : [];
    if (!(folders.length || files.length)) throw Error("Add at least one study source.");
    if(mode==="network" && folders.some(path=>!/^\\\\[^\\/]+\\[^\\/]+/.test(path))) throw Error("Enter a UNC path including the server and share.");
    if(mode==="zip" && files.some(file=>!file.name.toLowerCase().endsWith(".zip"))) throw Error("Choose a .zip file for ZIP archive import.");
    btn.disabled=true; btn.textContent="Preparing manifest...";
    const uploads=[];
    for(const f of files) uploads.push(await upload(f));
    const result=await send("/api/batches",{uploads,folders,schema_upload:await upload($("schema").files[0])});
    $("create").reset(); sourceMode($("sourceMethod").value); go("manifest",result.batch_id);
  } catch(e){reportError(e);} finally {btn.disabled=false;btn.textContent="Create manifest";}
};
async function route() {
  const ticket=++generation, [tab,id,view]=location.hash.slice(1).split("/");
  page=["new","manifest","batches","batch"].includes(tab)?tab:"new";
  if(id && /^[a-f0-9]{32}$/.test(id)) {if(bid!==id){reviewFilter="all";selectedStudy="";Object.keys(cursors).forEach(k=>delete cursors[k]);} bid=id;localStorage.setItem("batch",bid);}
  sub=view==="detailed"?"detailed":"summary"; notice();
  for(const t of ["new","manifest","batches","batch"]) $(t).hidden=page!==t;
  document.querySelectorAll("nav a").forEach(a=>a.classList.toggle("active",a.hash==="#"+page));
  if(page==="new") return;
  if(!bid && page!=="batches"){ $(page).innerHTML="<h1>"+(page==="batch"?"Batch":"Manifest")+'</h1><p>Select a batch from '+link("#batches","Batches")+' or '+link("#new","create a new batch")+".</p>";return;}
  $(page).innerHTML="<p>Loading…</p>";
  try {
    if(page==="batches") return await listBatches(ticket);
    if(page==="manifest") {
      const d=await api(base()+"/manifest");if(ticket!==generation)return;
      manifestData=d;manifestApproved=!!d.approval;medium=d.approval?.include_medium||false;excluded=new Set(d.approval?.excluded_studies||[]);
      return renderManifest();
    }
    await batchView(ticket);
  } catch(e){if(ticket===generation){$(page).innerHTML="";reportError(e);}}
}
function renderManifest(){
  const rows=manifestData.rows, approved=manifestData.approval;
  const eligible=r=>r.kind==="pair" && (r.status==="ready" || medium && r.confidence==="medium");
  const count=rows.filter(r=>eligible(r)&&!excluded.has(r.code)).length;
  const body=table("manifest",["Include","Study PDF and extracted file","Match","Status"],rows,r=>{
    const selection=r.kind==="pair" ? '<input type="checkbox" aria-label="Include '+esc(r.code)+'" data-pair="'+esc(r.code)+'" '+(eligible(r)&&!excluded.has(r.code)?"checked ":"")+(approved||!eligible(r)?"disabled":"")+'>' : "\u2014";
    const files=r.kind==="pair" ? '<small>'+esc(r.code)+' / '+esc(r.output_code)+'</small><dl class="file-pair"><dt>Study PDF</dt><dd>'+esc(r.original_pdf_name)+'</dd><dt>D2D file</dt><dd>'+esc(r.original_output_name)+'</dd></dl>' : esc(r.original_name||r.original_pdf_name||r.original_output_name);
    return [selection,files,r.confidence?tag(r.confidence):"\u2014",esc(r.reason||r.status)];
  });
  $("manifest").innerHTML='<h1>Check file pairs</h1><p class="sub">Confirm that each extraction belongs to the study PDF beside it.</p><article><div class="line"><h2>Manifest</h2><label><input id="medium" type="checkbox" '+(medium?"checked ":"")+(approved?"disabled":"")+'> Include medium-confidence pairs</label></div>'+body+'</article><div class="actions"><strong>'+count+' selected</strong>'+
    (approved?'<button class="primary" id="openBatch">Open batch</button>':'<button class="primary" id="approve" '+(!count?"disabled":"")+'>Approve selected pairs</button>')+'</div>';
  $("medium").onchange=e=>{medium=e.target.checked;renderManifest();};
  if($("openBatch"))$("openBatch").onclick=()=>go("batch",bid,"summary");
  if($("approve"))$("approve").onclick=async e=>{e.target.disabled=true;try{
    await send(base()+"/approve",{include_medium:medium,exclude:rows.filter(r=>eligible(r)&&excluded.has(r.code)).map(r=>r.code)});
    go("batch",bid,"summary");
  }catch(err){reportError(err);renderManifest();}};
  redraw.manifest=renderManifest;
}
async function listBatches(ticket){
  const batches=await api("/api/batches"); if(ticket!==generation)return;
  function draw(){ $("batches").innerHTML='<div class="line"><h1>Batches</h1><a class="button" href="#new">New batch</a></div>'+card("Batch history",table("list",["Batch","Created","Schema","Status","Progress","Manifest"],batches,r=>[
    link("#batch/"+r.batch_id+"/summary",short(r.batch_id)),esc(date(r.created)),esc(r.schema),tag(r.state),
    r.total_stages?esc(r.completed_stages+" / "+r.total_stages):"—",link("#manifest/"+r.batch_id,"View manifest")])) ;}
  redraw.list=draw;draw();
}
async function batchView(ticket){
  const result=await api(base()); if(ticket!==generation)return;
  $("batch").innerHTML='<div class="line"><h1>Batch '+esc(short(bid))+'</h1>'+link("#manifest/"+bid,"View manifest")+'</div><p class="sub">'+esc(result.schema)+'</p><div id="progress"></div><div id="content"></div>';
  progress(result);
  if(!result.has_results) return;
  const data=await Promise.all([api(base()+"/views/summary"),api(base()+"/views/detailed"),api(base()+"/reviews")]);
  if(ticket!==generation)return;[summary,detail,marks]=data; renderContent();
}
function progress(r){
  $("progress").dataset.state=r.state;
  const actions=[];
  if(["approved","interrupted","completed"].includes(r.state))actions.push(["run",r.state==="completed"?"Run again":"Run batch"]);
  if(!r.runner_active&&["paused","paused_budget"].includes(r.state))actions.push(["resume","Resume"]);
  if(r.state==="running")actions.push(["pause","Pause"]);
  if(["running","paused","paused_budget","interrupted"].includes(r.state))actions.push(["cancel","Cancel"]);
  const buttons=actions.map(([key,name])=>'<button class="'+(["run","resume"].includes(key)?"primary":"")+'" data-action="'+key+'">'+name+'</button>').join("");
  if (r.state==="completed" && r.has_results) {
    $("progress").innerHTML='<div class="run-strip">'+tag("completed")+'<span>'+esc(r.completed_stages)+' of '+esc(r.total_stages)+' stages</span>'+buttons.replace('class="primary"', 'class="quiet"')+'</div>';
    return;
  }
  const studies=r.studies||[], stats=r.total_stages?esc(r.completed_stages+" of "+r.total_stages+" stages"):"Awaiting manifest approval";
  $("progress").innerHTML='<article><div class="line"><h2>Run progress</h2>'+tag(r.state)+'</div><progress class="progress" max="'+(r.total_stages||1)+'" value="'+(r.completed_stages||0)+'"></progress> <small>'+stats+(r.eta_seconds!=null?' · ETA '+Math.ceil(r.eta_seconds)+' s':'')+'</small>'+
    (r.error?'<p>'+esc(r.error)+'</p>':'')+'<div class="actions">'+buttons+'</div>'+
    (studies.length && (!r.has_results||r.state!=="completed")?table("progressRows",["Study","State","Stage","Finished stages","ETA","Action"],studies,s=>[esc(s.code),tag(s.state),esc(s.error_message||s.stage||"—"),s.completed_stages,s.eta_seconds==null?"—":s.eta_seconds+" s",retry(s.code,s.state)]):"")+'</article>';
  redraw.progressRows=()=>progress(r);
}
function retry(code,state){return state==="not_processed" ? '<button data-action="retry" data-study="'+esc(code)+'">Retry study</button>':"—";}
async function downloadWorkbook(event){
  const button=event.currentTarget, batch=bid;
  button.disabled=true;button.textContent="Preparing download...";
  try {
    const response=await fetch(base()+"/excel");
    if(!response.ok){
      const body=await response.json().catch(()=>({}));
      throw Error(typeof body.detail==="string"?body.detail:"The workbook could not be downloaded.");
    }
    const blob=await response.blob();
    if(!blob.size)throw Error("The downloaded workbook was empty.");
    const url=URL.createObjectURL(blob), anchor=document.createElement("a");
    anchor.href=url;anchor.download="BATCH_"+batch+".xlsx";
    document.body.append(anchor);anchor.click();anchor.remove();
    setTimeout(()=>URL.revokeObjectURL(url),60000);
    if(batch===bid)notice("Workbook ready. Open Review queue in Excel to see the reviewed fields.");
  }catch(error){
    if(batch===bid)notice("Download failed. Close any open copy of the workbook and try again. "+error.message);
  }finally{
    button.disabled=false;button.textContent="Download Excel";
  }
}
function renderContent(){
  const area=$("content"); if(!area)return;
  const exportLink='<button id="exportBook">Download Excel</button>';
  area.innerHTML='<div class="line"><div class="tabs"><button id="sumTab" class="'+(sub==="summary"?"selected":"")+'">Summary</button><button id="detTab" class="'+(sub==="detailed"?"selected":"")+'">Detailed review</button></div>'+exportLink+'</div><div id="results"></div>';
  $("exportBook").onclick=downloadWorkbook;
  $("sumTab").onclick=()=>go("batch",bid,"summary");$("detTab").onclick=()=>go("batch",bid,"detailed");
  if(sub==="summary"){
    const t=summary.totals, rate=marks.metrics;
    function stats(key,title,data,field){
      return card(title,table(key,[field?"Field":"Group","Studies","Values","Correct","Defects","Review","Accuracy"],data,r=>[
        '<details><summary>'+esc(field?r.field:r.group)+'</summary>'+r.top_reasons.map(x=>'<p>'+esc(x.reason)+' ('+x.count+')</p>').join("")+
        r.examples.map(x=>'<p>'+esc(x.study)+' · '+esc(x.field)+' · D2D '+esc(showValue(x.d2d_value))+' · PDF '+esc(showValue(x.pdf_value))+'</p>').join("")+'</details>',r.studies,r.values,r.correct,r.defect,r.review,pct(r.accuracy_pct)]));}
    const studied=detail.studies.filter(s=>s.report);
    const flagged=studied.reduce((n,s)=>n+s.defect+s.review,0);
    const saved=marks.marks.filter(m=>m.mark).length;
    const one=detail.studies.length===1 && studied.length===1 ? studied[0] : null;
    const outcomes=one ? [["Correct fields",one.correct],["Defects",one.defect],["Need review",one.review],["Not extracted",one.not_extracted],["Not applicable",one.not_applicable]] :
      [["Studies passed",t.PASS],["Need review",t.REVIEW],["Failed",t.FAIL],["Not processed",t.not_processed]];
    const heading=one?esc(one.original_name||one.study):esc(detail.studies.length)+" studies";
    const next=flagged>saved?"Review unassessed fields":saved?"View assessments":"View study details";
    $("results").innerHTML='<article class="result-overview"><div class="line"><div><small>Validation results</small><h2>'+heading+'</h2></div>'+(one?tag(one.decision):"")+'</div>'+metrics(outcomes)+
      '<div class="review-entry"><span><strong>'+saved+' of '+flagged+'</strong> flagged fields assessed</span><button id="startReview" class="primary">'+next+'</button></div></article>'+
      '<p class="sub">'+Math.round(summary.run_info.active_seconds)+' s active &middot; '+(summary.run_info.prompt_tokens+summary.run_info.completion_tokens)+' tokens &middot; '+(summary.run_info.unpriced_calls?esc(summary.run_info.unpriced_calls)+' calls without pricing (USD '+esc(summary.run_info.cost_usd)+' recorded)':'USD '+esc(summary.run_info.cost_usd))+'</p>'+
      stats("groups","By group",summary.by_group,false)+stats("fields","By field",summary.by_field,true)+
      card("Group findings",summary.by_group.filter(g=>g.narrative).map(g=>'<section class="group-finding"><h3>'+esc(g.group)+'</h3><p>'+esc(g.narrative.text||g.narrative.status)+'</p></section>').join("")||'<p class="muted">No groups below the configured threshold.</p>')+
      card("Human review",'<p>'+esc(rate.validator_wrong)+' validator errors in '+esc(rate.adjudicated)+' resolved assessments · False-error rate '+pct(rate.false_error_rate_pct)+'</p>');
    $("startReview").onclick=()=>{
      reviewFilter=flagged>saved?"pending":saved?"saved":"all";
      selectedStudy="";cursors.queue=0;go("batch",bid,"detailed");
    };
    redraw.groups=redraw.fields=renderContent;return;
  }
  const studies=detail.studies;
  if(!studies.some(s=>s.study===selectedStudy))selectedStudy="";
  const studyTable=table("studies",["Study","Original file","Decision","Accuracy","Defects","Reviews","USD recorded","Downloads"],studies,s=>[
    esc(s.study||"—"),esc(s.original_name),tag(s.decision),pct(s.accuracy_pct),amount(s.defect),amount(s.review),esc(s.cost_usd),s.report?
    link("/viewer/"+bid+"/"+s.study,"Open report")+" · "+link(base()+"/studies/"+s.study+"/report","Report JSON")+" · "+link(base()+"/studies/"+s.study+"/organized","Organized JSON"):retry(s.study,s.decision)]);
  const all=new Map();
  for(const row of detail.review_queue) all.set(JSON.stringify([row.study,row.field]),row);
  for(const s of studies)for(const row of s.defects){const key=JSON.stringify([row.study,row.field]);if(!all.has(key))all.set(key,row);}
  const active=new Map(marks.marks.map(m=>[JSON.stringify([m.study,m.field]),m.mark]));
  const scoped=Array.from(all.values()).filter(r=>!selectedStudy||r.study===selectedStudy);
  const markOf=r=>active.get(JSON.stringify([r.study,r.field]));
  const actionable=r=>["review","defect"].includes(r.outcome);
  const saved=scoped.filter(r=>actionable(r)&&markOf(r)).length;
  const total=scoped.filter(actionable).length;
  const filters={
    all:["All in queue",()=>true],
    pending:["Unassessed",r=>actionable(r)&&!markOf(r)],
    specialist:["Needs specialist",r=>["Not sure","Pending specialist"].includes(markOf(r))],
    saved:["Assessed",r=>Boolean(markOf(r))]
  };
  reviewRows=scoped.filter(filters[reviewFilter][1]);
  const cards=paginate("queue",reviewRows,10,(slice,offset)=>slice.map((r,i)=>{
    const mark=markOf(r);
    return '<div class="finding"><div class="finding-main"><small>'+esc(r.study)+(r.critical?' \u00b7 Critical field':'')+'</small><h3>'+esc(r.field)+'</h3><span class="tag '+esc(r.outcome)+'">'+esc(r.outcome==="review"?"Needs review":r.outcome)+'</span></div><div class="finding-evidence"><small>'+esc(r.page?'PDF \u00b7 Page '+r.page:'Evidence')+'</small><p>'+esc(r.quote||r.reason||"No excerpt available.")+'</p></div><div class="finding-action">'+
      (actionable(r)?'<button data-assess="'+(offset+i)+'">'+esc(mark||"Assess field")+'</button>':'<small>Human sample</small>')+'</div></div>';
  }).join(""));
  const controls=Object.entries(filters).map(([key,[label,test]])=>'<button class="filter" aria-pressed="'+(key===reviewFilter)+'" data-filter="'+key+'">'+label+' <b>'+scoped.filter(test).length+'</b></button>').join("");
  $("results").innerHTML='<article class="review-work"><div class="line"><div><h2>Field review</h2><p class="muted">'+saved+' of '+total+' flagged fields assessed</p></div><label>Study <select id="studyFilter"><option value="">All studies</option>'+studies.filter(s=>s.report).map(s=>'<option '+(s.study===selectedStudy?"selected":"")+'>'+esc(s.study)+'</option>').join("")+'</select></label></div><div class="filters" aria-label="Review filters">'+controls+'</div>'+cards+'</article>'+
    card("Studies",studyTable)+card("Study findings",studies.map(s=>'<h3>'+esc(s.study||s.original_name)+'</h3><p class="narrative">'+esc(s.narrative?.text||s.reason||s.narrative?.status||"\u2014")+'</p>').join(""))+
    '<p class="export-guide">In Excel, open <strong>Review queue</strong> for queued fields and saved marks. <strong>Errors with evidence</strong> lists validator defects.</p>';
  $("studyFilter").onchange=e=>{selectedStudy=e.target.value;cursors.queue=0;renderContent();};
  redraw.studies=redraw.queue=renderContent;
}
async function openReview(i){
  selectedRow=reviewRows[i];const r=selectedRow, batch=bid;
  const h=await api(base()+"/history/"+r.study+"?field="+encodeURIComponent(r.field));
  if(batch!==bid||page!=="batch"||sub!=="detailed"||r!==selectedRow)return;
  historyData=h;
  const actor=JSON.parse(localStorage.getItem("d2dv:reviewer")||"{}");
  const last=h.events.find(e=>e.id===h.revision), current=h.events.find(e=>e.id===last?.active_id);
  const m=current ? {mark:current.status} : null;
  const evidenceValue=(value,missing)=>value==null||value===""?missing:showValue(value);
  $("reviewBody").innerHTML='<small>'+esc(r.study)+(r.critical?' \u00b7 Critical field':'')+'</small><h2 id="reviewTitle">'+esc(r.field)+'</h2><p class="assessment-state">'+tag(r.outcome)+' '+esc(m?.mark||"Awaiting your assessment")+'</p>'+
    '<div class="comparison"><section><h3>Extracted by D2D</h3><p>'+esc(evidenceValue(r.d2d_value,"No value extracted"))+'</p></section><section><h3>Value in the PDF</h3><p>'+esc(evidenceValue(r.pdf_value,"No value supplied"))+'</p></section></div>'+
    '<h3 class="section-label">Source evidence'+(r.page?' \u00b7 Page '+esc(r.page):'')+'</h3><blockquote>'+esc(r.quote||"No quote available.")+'</blockquote><p class="reason">'+esc(r.explanation||r.reason)+'</p><h3 class="section-label">Your assessment</h3><div class="grid"><label>Reviewer name<input id="reviewer" required maxlength="150" value="'+esc(actor.name)+'"></label><label>Role<select id="role"><option value="reviewer">Reviewer</option><option value="specialist">Specialist</option></select></label></div><label>Note (optional)<textarea maxlength="4000" id="note"></textarea></label><div class="actions">'+
    ["Error confirmed","Validator wrong","Not sure",...(m?.mark==="Pending specialist"?["Confirm"]:[]),...(m?.mark?["Undo"]:[])].map(x=>'<button data-mark="'+x+'">'+x+'</button>').join("")+'</div><p id="markMsg" role="status"></p><h3>History</h3><ul class="history">'+
    h.events.map(e=>'<li>'+esc(e.action)+' · '+esc(e.status)+' · '+esc(e.reviewer)+' ('+esc(e.role)+') · '+esc(new Date(e.created_at).toLocaleString("en-GB"))+' '+esc(e.note)+'</li>').join("")+'</ul>';
  $("role").value=actor.role||"reviewer";
  const confirmBtn=document.querySelector('button[data-mark="Confirm"]');
  $("role").onchange=()=>{if(confirmBtn)confirmBtn.disabled=$("role").value!=="specialist";};
  $("role").onchange();if(!$("review").open)$("review").showModal();
}
document.addEventListener("change",e=>{if(e.target.dataset.pair){if(e.target.checked)excluded.delete(e.target.dataset.pair);else excluded.add(e.target.dataset.pair);renderManifest();}});
document.addEventListener("click",async e=>{
  const b=e.target.closest("button");if(!b)return;
  try{
    if(b.dataset.filter){reviewFilter=b.dataset.filter;cursors.queue=0;renderContent();document.querySelector('[data-filter="'+reviewFilter+'"]').focus();}
    if(b.dataset.table){const k=b.dataset.table;cursors[k]+=Number(b.dataset.step);redraw[k]();}
    if(b.dataset.action){if(b.dataset.action==="cancel"&&!confirm("Cancel this batch?"))return;b.disabled=true;
      await send(base()+"/commands",{action:b.dataset.action,study:b.dataset.study||null});await route();}
    if(b.dataset.assess!=null)await openReview(Number(b.dataset.assess));
    if(b.dataset.mark){
      const name=$("reviewer").value.trim(),role=$("role").value;
      if(!name){$("reviewer").reportValidity();return;}
      localStorage.setItem("d2dv:reviewer",JSON.stringify({name,role}));b.disabled=true;
      const out=await send(base()+"/reviews",{study:selectedRow.study,field:selectedRow.field,action:b.dataset.mark,
        reviewer:name,role,note:$("note").value,revision:historyData.revision,report_hash:historyData.report_hash});
      $("review").close();await route();notice(out.excel_pending?"Assessment saved. Close the workbook before downloading the update.":"Assessment saved.");
    }
  }catch(err){b.disabled=false;if($("review").open)$("markMsg").textContent=err.message;else reportError(err);}
});
let polling=false;
setInterval(async()=>{
  if(polling||$("review").open)return;const ticket=generation;
  polling=true;try{
    if(page==="batches")await listBatches(ticket);
    else if(page==="batch"&&bid&&$("progress")){
      const r=await api(base());if(ticket!==generation)return;
      const previous=$("progress").dataset.state;progress(r);
      if(r.has_results&&(!$("sumTab")||previous!==r.state&&r.state==="completed"))await route();
    }
  }catch(e){if(ticket===generation)reportError(e);}finally{polling=false;}
},5000);
window.addEventListener("hashchange",route);route();
