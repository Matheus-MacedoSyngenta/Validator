"use strict";

function showFilePairs(data) {
  const container = $("manifest"), approved = data.approval, batch = bid;
  const studyRows = data.rows.filter(row => row.code && ["study","pair"].includes(row.kind));
  const available = data.rows.filter(row => row.output_sha256 && ["output","pair"].includes(row.kind));
  const unmatched = available.filter(row => row.kind === "output");
  const studies = [...studyRows, ...unmatched.map(() => null)];
  const outputs = [...studyRows.map(row => row.kind === "pair" ? row : null), ...unmatched];
  const schema = data.rows.find(row => row.kind === "schema" && row.status === "ready");
  const issues = data.rows.filter(row => row !== schema && !row.code && !row.output_sha256);
  const choices = new Map();
  const approvedCodes = new Set(approved?.approved_studies);
  const methods = {"source filename":"Source PDF named in output", "name and content":"Name and study details",
    "exact name":"Same filename", "content":"Study details", "name":"Similar filenames", "upload order":"Upload order",
    "producer manifest":"Declared by Doc2Data", "manual selection":"Manually paired"};
  let dragged = null;
  cursors.manifest = 0;

  function changed(i) {
    return studies[i]?.output_sha256 !== outputs[i]?.output_sha256;
  }
  function isMedium(i) {
    return !changed(i) && studies[i]?.confidence === "medium";
  }
  function selected(i) {
    const study = studies[i];
    if (!study || !outputs[i]) return false;
    if (approved) return approvedCodes.has(study.code);
    return choices.get(study.code) ?? !isMedium(i);
  }
  function match(i) {
    const study = studies[i], output = outputs[i];
    if (!study) return "Needs a study";
    if (!output) return "Needs an output";
    if (changed(i)) return "Manually paired";
    const method = methods[study.paired_by] || study.paired_by;
    return esc(method) + (isMedium(i) ? '<small>' +
      (study.reason === "ambiguous match" ? "Multiple possible matches" : "Check before including") + '</small>' : "");
  }
  function drawRow(study, i) {
    const output = outputs[i];
    const checkbox = study && output ? '<input type="checkbox" aria-label="Include '+esc(study.code)+'" data-include="'+i+'" '+
      (selected(i) ? "checked " : "") + (approved ? "disabled" : "") + ">" : "—";
    const title = study ? '<small>'+esc(study.code)+'</small><strong>'+esc(study.original_pdf_name)+'</strong>' : 'No study';
    let outputCell = output ? '<span>'+esc(output.original_output_name)+'</span>' : '<span class="empty-output">Drop an output here</span>';
    if (output && !approved) {
      outputCell = '<div class="output-file" draggable="true" data-drag="'+i+'" title="Drag output to another row">'+
        '<span class="grip" aria-hidden="true">⠿</span>'+outputCell+
        '<div class="move-controls"><button type="button" data-move="-1" aria-label="Move output in row '+(i+1)+' up" '+
        (i===0 ? "disabled" : "")+'>↑</button><button type="button" data-move="1" aria-label="Move output in row '+(i+1)+' down" '+
        (i===outputs.length-1 ? "disabled" : "")+'>↓</button></div></div>';
    } else if (!output && approved) outputCell = "No output";
    return '<tr data-slot="'+i+'"><td>'+checkbox+'</td><td class="study-file">'+title+'</td><td class="output-slot">'+outputCell+
      '</td><td class="match-basis">'+match(i)+'</td></tr>';
  }
  function draw() {
    const eligible = studies.filter((s,i) => s && outputs[i]).length;
    const count = studies.filter((s,i) => selected(i)).length;
    const body = paginate("manifest", studies, 40, (slice, start) => '<div class="tables"><table class="pairs-table">'+
      '<thead><tr><th>Include</th><th>Study report</th><th>D2D output</th><th>Match</th></tr></thead><tbody>'+
      slice.map((study,i) => drawRow(study, start+i)).join("")+'</tbody></table></div>');
    const otherFiles = issues.length ? '<details class="source-help"><summary>Other input files ('+issues.length+')</summary><ul>'+
      issues.map(r=>'<li>'+esc(r.original_name)+' · '+esc(r.status)+(r.reason && r.status!=="duplicate" ? ' · '+esc(r.reason) : '')+'</li>').join("")+'</ul></details>' : "";
    container.innerHTML = '<h1>Check file pairs</h1><p class="sub">'+(approved ?
      "These are the file pairs recorded at approval." :
      "Read each row from left to right. Drag an output or use the arrows to place it beside its study. Tick Include for each pair you want to run.")+
      '</p><article class="pairs-sheet"><div class="line"><p>Extraction schema · <strong>'+esc(schema?.original_name || "—")+'</strong></p>'+
      (approved || !eligible ? "" : '<label><input type="checkbox" id="selectPairs"> Include all paired studies</label>')+
      '</div>'+body+otherFiles+'</article><div class="actions"><strong>'+count+' of '+studyRows.length+' studies selected</strong>'+
      (approved ? '<button class="primary" id="openBatch">Open batch</button>' :
      '<button class="primary" id="approve" '+(count ? "" : "disabled")+'>Approve selected pairs</button>')+'</div>';
    if ($("selectPairs")) {
      $("selectPairs").checked = count === eligible;
      $("selectPairs").indeterminate = count > 0 && count < eligible;
    }
  }
  function move(from,to) {
    if (approved || from === to || to < 0 || to >= outputs.length || !outputs[from]) return;
    if (outputs[to]) outputs.splice(to, 0, outputs.splice(from,1)[0]);
    else if (from >= studyRows.length) { outputs[to] = outputs[from]; outputs.splice(from, 1); studies.pop(); }
    else { outputs[to] = outputs[from]; outputs[from] = null; }
    cursors.manifest = Math.floor(to / 40);
    draw();
    container.querySelector('[data-slot="'+to+'"] .move-controls button:not(:disabled)')?.focus();
  }
  container.onchange = e => {
    if (approved) return;
    if (e.target.id === "selectPairs") {
      studies.forEach((s,i) => { if (s && outputs[i]) choices.set(s.code, e.target.checked); });
      draw(); $("selectPairs").focus();
    } else if (e.target.dataset.include !== undefined) {
      const i = Number(e.target.dataset.include);
      choices.set(studies[i].code, e.target.checked);
      draw(); container.querySelector('[data-include="'+i+'"]').focus();
    }
  };
  container.ondragstart = e => {
    const file = e.target.closest("[data-drag]");
    if (!file || approved) return;
    dragged = Number(file.dataset.drag);
    e.dataTransfer.setData("text/plain", String(dragged));
    e.dataTransfer.effectAllowed = "move";
  };
  container.ondragover = e => {
    const row = e.target.closest("[data-slot]");
    if (dragged === null || !row) return;
    e.preventDefault(); e.dataTransfer.dropEffect = "move";
    container.querySelector(".drop-target")?.classList.remove("drop-target");
    row.classList.add("drop-target");
  };
  container.ondragend = () => { dragged = null; container.querySelector(".drop-target")?.classList.remove("drop-target"); };
  container.ondrop = e => {
    const row = e.target.closest("[data-slot]");
    if (dragged === null || !row) return;
    e.preventDefault(); move(dragged, Number(row.dataset.slot)); container.ondragend();
  };
  container.onclick = async e => {
    const button = e.target.closest("button");
    if (!button) return;
    if (button.dataset.move) {
      const i = Number(button.closest("[data-slot]").dataset.slot);
      move(i, i+Number(button.dataset.move));
    } else if (button.id === "openBatch") go("batch",batch,"summary");
    else if (button.id === "approve" && !container.inert) {
      const includeMedium = studies.some((s,i) => selected(i) && isMedium(i));
      const exclude = studyRows.filter((s,i) => outputs[i] && (includeMedium || !isMedium(i)) && !selected(i)).map(s=>s.code);
      const payload = {include_medium:includeMedium, exclude};
      if (studyRows.some((s,i) => (s.output_sha256 || null) !== (outputs[i]?.output_sha256 || null))) {
        payload.assignments = Object.fromEntries(studyRows.flatMap((s,i)=>outputs[i] ? [[s.code, outputs[i].output_sha256]] : []));
      }
      try {
        container.inert = true; button.textContent = "Saving pairs…";
        await send("/api/batches/"+batch+"/approve",payload);
        if (page === "manifest" && bid === batch) go("batch",batch,"summary");
      } catch (err) { reportError(err); draw(); }
      finally { container.inert = false; }
    }
  };
  redraw.manifest = draw;
  draw();
}
