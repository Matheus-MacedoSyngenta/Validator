// Finds the uploaded files whatever the form or the web app named them: the study PDF, the D2D output (.json) and,
// optionally, the D2D schema or prompt (.json / .txt / .md) that defines the fields.
const out = [];
const items = $input.all();
for (let i = 0; i < items.length; i++) {
  const item = items[i];
  const bin = item.binary || {};
  const files = {};
  const jsons = [];
  let schemaText = null, schemaName = null;
  for (const [key, v] of Object.entries(bin)) {
    const name = String(v.fileName || '').toLowerCase();
    const type = String(v.mimeType || '').toLowerCase();
    if (type.includes('pdf') || name.endsWith('.pdf')) { files.pdf = v; continue; }
    const text = (await this.helpers.getBinaryDataBuffer(i, key)).toString('utf8');
    if (/schema|prompt/i.test(key) || /^schema__/.test(name) || /\.(txt|md)$/.test(name)) { schemaText = text; schemaName = String(v.fileName || '').replace(/^schema__/, ''); continue; }
    jsons.push({ key, v, text });
  }
  // two JSON files and no clear name: the one that looks like a JSON Schema is the schema
  if (jsons.length > 1 && !schemaText) {
    const looksSchema = (t) => { try { const o = JSON.parse(t); return !!(o && (o.$schema || (o.type === 'object' && o.properties))); } catch (e) { return false; } };
    const k = jsons.findIndex((j) => looksSchema(j.text));
    if (k >= 0) { schemaText = jsons[k].text; schemaName = jsons[k].v.fileName; jsons.splice(k, 1); }
  }
  if (jsons.length) files.json = jsons[0].v;
  if (!files.pdf) throw new Error('No PDF was uploaded. Please upload the study PDF.');
  if (!files.json) throw new Error('No .json file was uploaded. Please upload the D2D output.');
  const j = { ...((item.json || {}).body || {}), ...(item.json || {}) };   // form fields, or web-app fields (body)
  const aiKey = Object.keys(j).find((k) => /ai.?confirmation/i.test(k));
  out.push({
    json: {
      run_ai_confirmation: aiKey ? j[aiKey] : 'No',
      pdf_file_name: files.pdf.fileName,
      json_file_name: files.json.fileName,
      d2d_schema_file: schemaName,
      d2d_schema_text: schemaText,
      d2d_text: jsons[0] ? jsons[0].text : null,     // the D2D output exactly as received (for the format check)
      submitted_at: j.submittedAt || j.job_started_at || null,
      job_id: j.job_id || null,                     // set only for requests from the web app
    },
    binary: files,
  });
}
return out;
