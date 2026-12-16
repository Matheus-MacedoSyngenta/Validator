// Runs the audited n8n code (Stage 1 rules -> Build Review Units -> Final Report) on a fictitious kit,
// outside n8n, with a simulated AI that answers "correct" with no quote. Shows the exact inputs each file expects.
// Usage: node reference/n8n_code/run_pipeline_example.js tests/kits/d2d_output_FICTITIOUS.json [schema.json]
const path = require('path'), fs = require('fs');
const { run } = require('./harness.js');
const here = __dirname, root = path.join(here, '..', '..');
const d2dFile = process.argv[2] || path.join(root, 'tests/kits/d2d_output_FICTITIOUS.json');
const schemaFile = process.argv[3] || null;
const pages = JSON.parse(fs.readFileSync(path.join(root, 'tests/kits/pages_text.json'), 'utf8')); // array: one string per page
const d2d = JSON.parse(fs.readFileSync(d2dFile, 'utf8'));
// What the "Normalize Uploaded Files" node provided in n8n:
const normalized = { pdf_file_name: 'study.pdf', json_file_name: path.basename(d2dFile), run_ai_confirmation: 'Yes',
  d2d_schema_text: schemaFile ? fs.readFileSync(schemaFile, 'utf8') : null, d2d_schema_file: schemaFile };
// Stage 1 input = reading result: page texts + OCR info
const stage1 = run(path.join(here, 's1_stage1.js'),
  [{ json: { text: pages, d2d, ocr_pages: [], scanned_pages: [], uncertain_pages: [], ocr_status: 'not needed' } }],
  { 'Normalize Uploaded Files': [{ json: normalized }] })[0].json;
const units = run(path.join(here, 's2_build_units.js'), [{ json: stage1 }]); // one item per AI review unit
// The AI node returned, per unit: { output: { field_verdicts: [ {field, status, pdf_quote, pdf_page, pdf_value, explanation} ] } }
const ai = units.map(u => ({ json: { output: { field_verdicts: u.json.fields_to_check.map(f => ({ field: f, status: 'correct', pdf_quote: '', explanation: 'simulated' })) } } }));
const report = run(path.join(here, 's2_final_report.js'), ai,
  { 'When Called by Stage 1': [{ json: stage1 }], 'Build Review Units': units })[0].json.report;
console.log(JSON.stringify(report.summary, null, 1));
