// The same local acceptance flow runs with Playwright or the installed Chromium DevTools endpoint.
const fs = require("node:fs");
const path = require("node:path");
const {spawn} = require("node:child_process");
const {setTimeout: sleep} = require("node:timers/promises");
const [url, browser, inputs, output, profile] = process.argv.slice(2);
const flags = ["--headless", "--no-sandbox", "--disable-gpu", "--disable-extensions", "--no-first-run",
  "--disable-background-networking", "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"];
async function waitFor(check, label) {
  const deadline=Date.now()+45000;
  while (Date.now()<deadline) {if (await check()) return; await sleep(100);}
  throw Error("Timed out waiting for "+label);
}
async function driver() {
  let playwright;
  try { playwright = require("playwright-core"); } catch (e) { if (e.code!=="MODULE_NOT_FOUND") throw e; }
  if(playwright) {
    const instance=await playwright.chromium.launch({executablePath:browser,args:flags});
    const page=await instance.newPage({viewport:{width:1360,height:960}});
    return {engine:"Playwright",resize:(width,height)=>page.setViewportSize({width,height}),goto:u=>page.goto(u),js:s=>page.evaluate(s),
      files:(selector,files)=>page.locator(selector).setInputFiles(files),
      shot:name=>page.screenshot({path:path.join(output,name+".png")}),close:()=>instance.close()};
  }
  const proc=spawn(browser,[...flags,"--remote-debugging-port=0","--user-data-dir="+profile,"about:blank"],
    {stdio:"ignore",windowsHide:true});
  const active=path.join(profile,"DevToolsActivePort");
  try {
    let port;
    await waitFor(()=>{
      try {
        const lines=fs.readFileSync(active,"utf8").trim().split(/\r?\n/);
        if(lines.length>=2 && /^\d+$/.test(lines[0]))port=lines[0];
        return Boolean(port);
      } catch(e) {
        if(!["ENOENT","EBUSY","EACCES","EPERM"].includes(e.code))throw e;
        return false;
      }
    },"browser");
    const list=await (await fetch("http://127.0.0.1:"+port+"/json/list")).json();
    const tab=list.find(t=>t.type==="page"), ws=new WebSocket(tab.webSocketDebuggerUrl);
    await new Promise((resolve,reject)=>{ws.onopen=resolve;ws.onerror=reject;});
    let id=0;const pending=new Map();
    ws.onmessage=e=>{const msg=JSON.parse(e.data);if(!pending.has(msg.id))return;
      const [resolve,reject]=pending.get(msg.id);pending.delete(msg.id);
      if(msg.error)reject(Error(msg.error.message));else resolve(msg.result);};
    const rpc=(method,params={})=>new Promise((resolve,reject)=>{pending.set(++id,[resolve,reject]);ws.send(JSON.stringify({method,params,id}));});
    await rpc("Emulation.setDeviceMetricsOverride",{width:1360,height:960,deviceScaleFactor:1,mobile:false});
    return {engine:"Edge DevTools",resize:(width,height)=>rpc("Emulation.setDeviceMetricsOverride",{width,height,deviceScaleFactor:1,mobile:false}),goto:u=>rpc("Page.navigate",{url:u}),
      js:async expression=>{const r=await rpc("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true});
        if(r.exceptionDetails)throw Error(r.exceptionDetails.exception?.description||r.exceptionDetails.text);return r.result.value;},
      files:async(selector,files)=>{const {root}=await rpc("DOM.getDocument");
        const {nodeId}=await rpc("DOM.querySelector",{nodeId:root.nodeId,selector});await rpc("DOM.setFileInputFiles",{nodeId,files});},
      shot:async name=>{const r=await rpc("Page.captureScreenshot",{format:"png"});fs.writeFileSync(path.join(output,name+".png"),Buffer.from(r.data,"base64"));},
      close:async()=>{await rpc("Browser.close").catch(()=>{});ws.close();}};
  } catch(e) {proc.kill();throw e;}
}
(async()=>{
  fs.mkdirSync(output,{recursive:true});
  const b=await driver();
  const ready=(expr,name)=>waitFor(()=>b.js(expr),name);
  const click=sel=>b.js("document.querySelector("+JSON.stringify(sel)+").click()");
  const selectSource=value=>b.js("{const menu=document.querySelector('#sourceMethod'); menu.value="+JSON.stringify(value)+"; menu.dispatchEvent(new Event('change'));}");
  try {
    await b.goto(url);
    await ready("document.querySelector('#new') && !document.querySelector('#new').hidden","New batch");
    await ready("Array.from(document.querySelector('#sourceMethod').options, o => o.value).join(',') === 'upload,zip,folder,network'", "available study sources");
    await selectSource("network");
    await ready("document.querySelector('#folders').required && document.querySelector('#sourceInstructions').textContent.includes('read access')", "network share intake");
    await selectSource("folder");
    await ready("document.querySelector('#folders').required && !document.querySelector('#folderPanel').hidden","folder instructions");
    await b.js("const el=document.querySelector('#folders'); el.value=String.fromCharCode(34)+'Folder with spaces'+String.fromCharCode(34); el.dispatchEvent(new Event('input'))");
    await ready("document.querySelector('#sourcePreview').textContent === 'Folder with spaces'","folder preview");
    await b.resize(390,844);
    await ready("document.documentElement.scrollWidth <= innerWidth","mobile folder setup");
    await b.resize(1360,960);
    await selectSource("upload");
    await b.files("#studies",[path.join(inputs,"fixture.pdf")]);
    await b.files("#studies",[path.join(path.dirname(inputs),"another.pdf")]);
    await click("#studiesList li:nth-child(2) button");
    await ready("document.querySelector('#studiesList').children.length===1","remove a study without refreshing");
    await b.files("#studies",[path.join(path.dirname(inputs),"another.pdf")]);
    await b.files("#outputs",[path.join(path.dirname(inputs),"other.json")]);
    await b.files("#outputs",[path.join(inputs,"fixture_output.json")]);
    await b.files("#schema",[path.join(inputs,"sispa_schema.json")]);
    await ready("document.querySelector('#schemaPreview').textContent === 'sispa_schema.json' && document.querySelector('#sourcePreview').textContent === '2 studies · 2 outputs'","selected inputs");
    await click("#removeSchema");
    await ready("document.querySelector('#schema').files.length===0","remove schema");
    await b.files("#schema",[path.join(inputs,"sispa_schema.json")]);
    await ready("document.querySelector('#schemaAction').textContent === 'Replace file' && document.querySelector('#schemaName').textContent === 'sispa_schema.json'","English attachment state");
    await b.shot("01-new-batch");
    await click("#createBtn");
    await ready("document.querySelector('[data-slot=\"0\"] .study-file')?.textContent.includes('fixture.pdf') && document.querySelector('[data-slot=\"0\"] .output-slot')?.textContent.includes('other.json')","upload order");
    await click('[data-include="0"]');
    await ready("document.querySelector('[data-include=\"0\"]').checked && !document.querySelector('[data-include=\"1\"]').checked","individual medium-confidence selection");
    await click('[data-slot="0"] [data-move="1"]');
    await click('[data-slot="1"] [data-move="-1"]');
    await b.js(`{const drag = document.querySelector('[data-drag="1"]'), target = document.querySelector('[data-slot="0"] .output-slot');
      const dataTransfer = new DataTransfer();
      for (const [node, type] of [[drag,"dragstart"],[target,"dragover"],[target,"drop"]]) {
        node.dispatchEvent(new DragEvent(type,{bubbles:true,cancelable:true,dataTransfer}));
      }}`);
    await ready("document.querySelector('[data-slot=\"0\"] .output-slot').textContent.includes('fixture_output.json') && document.querySelector('[data-slot=\"0\"] .match-basis').textContent.includes('Manually paired')","drag output beside its study");
    await click('[data-include="1"]');
    await b.resize(390,844);
    await ready("document.documentElement.scrollWidth <= innerWidth","mobile file pairs");
    await b.resize(1360,960);
    await b.shot("02-manifest");await click("#approve");
    await ready("!!document.querySelector('[data-action=run]')","Run batch");
    await ready(`(async()=>{const m=await (await fetch('/api/batches/'+location.hash.split('/')[1]+'/manifest')).json();
      return m.approval?.approved_studies.join() === 'STY0001' &&
        m.rows.find(r=>r.code==='STY0001')?.original_output_name==='fixture_output.json';
      })()`,"approved pair preserved on server");
    await click("[data-action=run]");
    await ready("!!document.querySelector('#sumTab')","completed kit summary");
    await b.shot("04-summary");
    await click("#startReview");await ready("!!document.querySelector('#studyFilter')","Detailed");
    await ready("document.querySelector('[data-filter=pending]')?.getAttribute('aria-pressed') === 'true'","unassessed fields");
    await b.shot("05-detailed");
    const reportLink=await b.js("document.querySelector('a[href^=\"/viewer/\"]').href");
    await click("[data-assess]");
    await ready("document.querySelector('#review').open && !!document.querySelector('#role')","Assessment");
    await ready("document.querySelectorAll('#review .comparison section').length === 2","PDF and extraction comparison");
    await b.js("document.querySelector('#reviewer').value='Kit reviewer'; document.querySelector('#note').value='Fictitious pilot assessment.'");
    await b.shot("06-field-review");await click("[data-mark='Not sure']");
    await ready("!document.querySelector('#review').open && document.querySelector('#notice').textContent.includes('saved')","saved assessment");
    await click("[data-filter=specialist]");
    await ready("document.querySelector('.finding [data-assess]')?.textContent === 'Not sure'","saved specialist referral");
    await b.resize(390,844);
    await ready("document.documentElement.scrollWidth <= innerWidth", "review queue at mobile width");
    await click("[data-assess]");
    await ready("document.querySelector('#review').open && getComputedStyle(document.querySelector('.comparison')).gridTemplateColumns.split(' ').length === 1","stacked mobile assessment");
    await click("dialog .close");
    await b.resize(1360,960);
    await click("#exportBook");
    await ready("document.querySelector('#notice').textContent.includes('Workbook ready')","review workbook download");
    await click("nav a[href='#batches']");await ready("!!document.querySelector('#batches table tbody tr')","Batches");
    await b.shot("03-batches");await b.goto(reportLink);
    await ready("document.getElementById('tFields')?.textContent === 'Values (10)'","v5 study report");
    await b.shot("07-study-report");
    await b.goto(url+"/#new");
    await ready("!!document.querySelector('#sourceMethod') && !document.querySelector('#new').hidden","new folder batch");
    await selectSource("folder");
    await b.js("document.querySelector('#folders').value="+JSON.stringify('"'+inputs+'"')+";document.querySelector('#folders').dispatchEvent(new Event('input'))");
    await b.files("#schema",[path.join(inputs,"sispa_schema.json")]);
    await b.shot("08-local-folders");
    await click("#createBtn");
    await ready("document.querySelector('#manifest .output-slot')?.textContent.includes('fixture_output.json')","pair from local folder");
    await click("nav a[href='#new']");
    await selectSource("zip");
    await b.files("#archives",[path.join(path.dirname(inputs),"study-kit.zip")]);
    await b.files("#schema",[path.join(inputs,"sispa_schema.json")]);
    await ready("document.querySelector('#sourcePreview').textContent === 'study-kit.zip'","archive preview");
    await click("#createBtn");
    await ready("document.querySelector('#manifest .output-slot')?.textContent.includes('fixture_output.json') && !document.querySelector('#manifest').hidden","pair from ZIP archive");
    console.log(b.engine+" completed the browser flow.");
  } catch(e) {
    const state=await b.js("JSON.stringify({path:location.pathname,ready:document.readyState,form:!!document.querySelector('#create'),error:document.querySelector('.error-code')?.textContent})").catch(()=>"unavailable");
    throw Error(e.message+" "+state);
  } finally {await b.close();}
})().catch(e=>{console.error(e.message);process.exitCode=1;});
