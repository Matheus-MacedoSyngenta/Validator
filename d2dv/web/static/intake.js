"use strict";

function setupIntake() {
  const files = {studies: [], outputs: [], archives: []};
  const form = $("create");
  let mode = "upload";

  function folders() {
    return $("folders").value.split(/\r?\n/).map(line => line.trim().replace(/^"(.*)"$/, "$1")).filter(Boolean);
  }

  function preview() {
    const schema = $("schema").files[0];
    $("schemaPreview").textContent = schema?.name || "No schema selected";
    $("schemaName").textContent = schema?.name || "No file attached";
    $("schemaAction").textContent = schema ? "Replace file" : "Attach file";
    $("removeSchema").hidden = !schema;
    $("sourceLabel").textContent = $("sourceMethod").selectedOptions[0].textContent;
    if (mode === "upload") {
      const count = (items, one, many) => items.length + " " + (items.length === 1 ? one : many);
      $("sourcePreview").textContent = count(files.studies, "study", "studies") + " · " + count(files.outputs, "output", "outputs");
    } else {
      const names = mode === "zip" ? files.archives.map(file => file.name) : folders();
      $("sourcePreview").textContent = names.slice(0, 3).join(", ") + (names.length > 3 ? " +" + (names.length-3) + " more" : "");
      if (!names.length) $("sourcePreview").textContent = mode === "zip" ? "No archives selected" : "No folders entered";
    }
  }

  function drawList(id) {
    $(id + "List").innerHTML = files[id].map((file, index) => '<li><div><span>' + esc(file.name) +
      '</span><button type="button" class="text-button" data-remove="' + index + '" aria-label="Remove ' +
      esc(file.name) + '">Remove</button></div></li>').join("");
    preview();
  }

  function add(id, additions) {
    const accepted = $(id).accept.split(",");
    const invalid = additions.find(file => !accepted.some(ext => file.name.toLowerCase().endsWith(ext)));
    if (invalid) { notice("Choose a supported file for this list. Check " + invalid.name + "."); return; }
    notice();
    files[id].push(...additions);
    drawList(id);
  }

  for (const id of Object.keys(files)) {
    const picker = $(id), drop = picker.closest(".drop");
    picker.onchange = () => { add(id, Array.from(picker.files)); picker.value = ""; };
    drop.ondragover = e => { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; };
    drop.ondrop = e => { e.preventDefault(); add(id, Array.from(e.dataTransfer.files)); };
    $(id + "List").onclick = e => {
      const button = e.target.closest("[data-remove]");
      if (!button) return;
      const index = Number(button.dataset.remove);
      files[id].splice(index, 1);
      drawList(id);
      ($(id + "List").querySelectorAll("button")[Math.min(index, files[id].length - 1)] || picker).focus();
    };
  }
  function setMode() {
    mode = $("sourceMethod").value;
    const local = mode === "folder" || mode === "network";
    $("uploadPanel").hidden = mode !== "upload";
    $("zipPanel").hidden = mode !== "zip";
    $("folderPanel").hidden = !local;
    $("folders").required = local;
    $("folders").disabled = !local;
    $("folderHelp").hidden = mode === "network";
    $("sourceInstructions").hidden = mode !== "network";
    $("sourceInstructions").textContent = mode === "network" ?
      "Paste a shared folder path beginning with two backslashes. The Windows account running the validator needs read access." : "";
    $("folders").placeholder = mode === "network" ? String.raw`\\server\share\Studies` : String.raw`C:\Studies\January`;
    preview();
  }
  $("sourceMethod").onchange = setMode;
  $("folders").oninput = $("schema").onchange = preview;
  $("removeSchema").onclick = () => { $("schema").value = ""; preview(); $("schema").focus(); };
  setMode();
  api("/api/workspace").then(workspace => {
    $("storageNotice").hidden = !workspace.temporary_storage;
    $("workspaceName").textContent = workspace.server_folders ? "Local workspace" : "Remote test workspace";
    if (workspace.server_folders) {
      $("sourceMethod").add(new Option("Local or synced folders", "folder"));
      $("sourceMethod").add(new Option("Network share (UNC)", "network"));
    }
  }).catch(reportError);

  async function upload(file) {
    return (await api("/api/uploads?name=" + encodeURIComponent(file.name), {method:"PUT", body:file})).upload;
  }
  async function uploadFiles(list) {
    const tokens = [];
    for (const file of list) tokens.push(await upload(file));
    return tokens;
  }
  form.onsubmit = async e => {
    e.preventDefault();
    if (form.inert) return;
    notice();
    try {
      if (mode === "upload" && (!files.studies.length || !files.outputs.length)) throw Error("Choose at least one study and one D2D output.");
      if (mode === "zip" && !files.archives.length) throw Error("Choose a ZIP archive.");
      if ((mode === "folder" || mode === "network") && !folders().length) throw Error("Enter a folder path.");
      if (mode === "network" && folders().some(path => !/^\\\\[^\\/]+[\\/][^\\/]+/.test(path))) throw Error("Enter a UNC path including the server and share.");
      form.inert = true;
      $("createBtn").textContent = "Preparing file pairs…";
      const body = {schema_upload: await upload($("schema").files[0])};
      if (mode === "upload") {
        body.study_uploads = await uploadFiles(files.studies);
        body.output_uploads = await uploadFiles(files.outputs);
      } else if (mode === "zip") {
        body.uploads = await uploadFiles(files.archives);
      } else {
        body.folders = folders();
      }
      const result = await send("/api/batches", body);
      form.reset();
      for (const id of Object.keys(files)) { files[id] = []; drawList(id); }
      setMode();
      go("manifest", result.batch_id);
    } catch (err) { reportError(err); }
    finally { form.inert = false; $("createBtn").textContent = "Check file pairs"; }
  };
}
