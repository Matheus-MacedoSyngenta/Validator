/**
 * D2D Validator — Layer 0: rule-based checks (NO AI).
 * Input : d2d  = D2D output JSON ({metadata, response}) ; pages = array of page texts (index 0 = page 1)
 * Output: { findings: [...], records: [...] }  — one finding per problem, with field_path and reason.
 * Written as plain JavaScript so it can be pasted into an n8n Code node unchanged.
 */
// ---------- tolerant text matching, used ONLY on pages read by OCR (scans can misread a few characters)
const squash = (t) => String(t ?? '').normalize('NFKC').toLowerCase().replace(/[^a-z0-9]/g, '');
const OCR_MAP = { o: '0', l: '1', i: '1', s: '5', b: '8', z: '2', g: '9', q: '9' };
const ocrFold = (t) => squash(t).replace(/rn/g, 'm').replace(/[olisbzgq]/g, (c) => OCR_MAP[c]);
function editDistance(a, b) {
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    prev = cur;
  }
  return prev[b.length];
}
// is `needle` (any text) inside `foldedPage` (ocrFold of the page), allowing ~12% misread characters?
function nearIncludes(foldedPage, needle) {
  const n = ocrFold(needle);
  if (!n) return false;
  if (foldedPage.includes(n)) return true;
  if (n.length < 12) return false;
  let hits = 0, grams = 0;
  for (let k = 0; k + 4 <= n.length; k += 2) { grams++; if (foldedPage.includes(n.slice(k, k + 4))) hits++; }
  if (hits < grams * 0.5) return false;
  const maxD = Math.floor(n.length * 0.12);
  let col = Array.from({ length: n.length + 1 }, (_, j) => j);
  for (let i = 0; i < foldedPage.length; i++) {
    const nxt = [0], c = foldedPage[i];
    for (let j = 1; j <= n.length; j++) nxt[j] = Math.min(col[j] + 1, nxt[j - 1] + 1, col[j - 1] + (n[j - 1] === c ? 0 : 1));
    if (nxt[n.length] <= maxD) return true;
    col = nxt;
  }
  return false;
}
// could the difference between two readings of the same text be an OCR misread? (38.4 vs 384, 0 vs O, 1 vs l)
function ocrExplainable(a, b) {
  const show = (v) => (Array.isArray(v) ? v.join(' ') : v);
  const x = ocrFold(show(a)), y = ocrFold(show(b));
  if (!x || !y) return false;
  if (x === y) return true;
  const len = Math.max(x.length, y.length);
  return len >= 15 && editDistance(x, y) <= Math.floor(len * 0.1);
}

// page citations: '21' -> [21]; '42 of 60' -> [42]; '13-15' -> [13, 14, 15]; '1 and 29' -> [1, 29]
function citedPages(v) {
  const out = [];
  const s = String(v ?? '').replace(/\s*(of|\/)\s*\d+\s*(pages?)?/gi, '');
  for (const part of s.split(/[;,&]|\band\b/i)) {
    const m = part.match(/(\d+)\s*(?:[–-]|to)\s*(\d+)/i);
    if (m) { for (let p = +m[1]; p <= +m[2] && p - m[1] < 30; p++) out.push(p); continue; }
    const n = part.match(/\d+/);
    if (n) out.push(+n[0]);
  }
  return out;
}

function runRuleChecks(d2d, pages, ocrPages = [], uncertainPages = null) {
  const R = d2d.response || d2d;
  const findings = [];
  const records = [];
  const add = (field_path, status, severity, reason, extra = {}) =>
    findings.push({ field_path, validation_status: status, severity, check: 'rule_based', reason, ...extra });

  const EVIDENCE_VOCAB = ['Reported', 'Not reported', 'Not applicable', 'Unreadable / needs review', 'Conflicting evidence'];
  const SENTINELS = ['Not applicable', 'Not reported', 'Composite'];
  const QUAL_CHARS = ['>', '<', '≥', '≤'];
  const norm = (t) => String(t ?? '').replace(/\s+/g, ' ').trim().toLowerCase();
  const pageTexts = pages.map(norm);
  const N = pages.length;
  const ocrSet = new Set(ocrPages);
  const uncertainSet = new Set(uncertainPages || ocrPages);   // pages where a missing quote may be a reading problem
  const unreadSet = new Set([...uncertainSet].filter((p) => !ocrSet.has(p)));   // pages that should have been read by OCR but were not
  const folded = pages.map((t, i) => (ocrSet.has(i + 1) ? ocrFold(t) : null));
  const pageHas = (p, pc) => (pageTexts[p - 1] || '').includes(pc) || (ocrSet.has(p) && nearIncludes(folded[p - 1], pc));
  const ocrUnverified = [];

  // ---------- 1. Collect every record that carries evidence (any depth)
  function walk(obj, path) {
    if (Array.isArray(obj)) {
      obj.forEach((v, i) => {
        const k0 = v && typeof v === 'object' ? Object.keys(v)[0] : null;   // record's own ID, e.g. EP-01
        const label = k0 && k0.endsWith('_id') && typeof v[k0] === 'string' ? v[k0] : i;
        walk(v, `${path}[${label}]`);
      });
      return;
    }
    if (obj && typeof obj === 'object') {
      if ('evidence_status' in obj || 'exact_evidence' in obj) records.push({ path, obj });
      for (const [k, v] of Object.entries(obj)) walk(v, path ? `${path}.${k}` : k);
    }
  }
  walk(R, '');

  // ---------- 2. Parent IDs (namespaces) and duplicates
  const PARENTS = {
    material_id: ['materials', 'material_id'], test_activity_id: ['test_activities', 'test_activity_id'],
    organism_cohort_id: ['organism_cohorts', 'organism_cohort_id'], treatment_group_id: ['treatment_groups', 'treatment_group_id'],
    replicate_id: ['replicates', 'replicate_id'], analytical_method_id: ['analytical_methods', 'analytical_method_id'],
    statistical_method_id: ['statistical_methods', 'statistical_method_id'], object_id: ['document_objects', 'object_id'],
  };
  const parentIds = {};
  for (const [rel, [list, key]] of Object.entries(PARENTS)) {
    const ids = (R[list] || []).map((x) => x[key]);
    parentIds[rel] = new Set(ids);
    const seen = new Set();
    ids.forEach((id, i) => { if (seen.has(id)) add(`${list}[${i}].${key}`, 'structural_error', 'major', `Duplicate ID ${id} in ${list}.`); seen.add(id); });
  }
  const endpointIds = new Set((R.derived_endpoints || []).map((x) => x.endpoint_id));

  // ---------- 3. Per-record checks
  let brokenRefs = 0;
  for (const { path, obj } of records) {
    // 3a. closed vocabulary
    if (obj.evidence_status !== undefined && !EVIDENCE_VOCAB.includes(obj.evidence_status))
      add(`${path}.evidence_status`, 'structural_error', 'minor', `Value "${obj.evidence_status}" is outside the closed vocabulary.`);

    // 3b. referential integrity (skip the parent's own key)
    for (const rel of Object.keys(PARENTS)) {
      if (!(rel in obj)) continue;
      const v = obj[rel];
      const [list, key] = PARENTS[rel];
      if (path.startsWith(list + '[') && path.split('.').length === 1 && rel === key) continue;
      // 3b'. empty link where only ONE parent exists: the link is known, so empty / "Not reported" is a missing link
      if ((v === null || v === undefined || v === '' || v === 'Not reported') && parentIds[rel].size === 1) {
        const only = [...parentIds[rel]][0];
        add(`${path}.${rel}`, 'missing_link', 'major', `Link is ${v === 'Not reported' ? '"Not reported"' : 'empty'}, but ${list} has exactly one record (${only}), so the link is known: it belongs to ${only}, or its own parent record is missing from ${list}.`);
        continue;
      }
      if (v === null || v === undefined || SENTINELS.includes(v)) continue;
      if (!parentIds[rel].has(v)) { brokenRefs++; add(`${path}.${rel}`, 'broken_reference', 'major', `"${v}" does not exist in ${list}.`); }
    }
    if (obj.related_endpoint_ids) String(obj.related_endpoint_ids).split(';').map((s) => s.trim()).filter(Boolean)
      .forEach((id) => { if (!endpointIds.has(id)) { brokenRefs++; add(`${path}.related_endpoint_ids`, 'broken_reference', 'major', `"${id}" does not exist in derived_endpoints.`); } });

    // 3c. literal / qualifier / numeric consistency (fields named X_literal, X_qualifier, X_numeric)
    for (const k of Object.keys(obj)) {
      if (!k.endsWith('_literal')) continue;
      const base = k.slice(0, -'_literal'.length);
      const lit = obj[k];
      if (typeof lit !== 'string' || !lit.trim()) continue;
      const qual = obj[`${base}_qualifier`];
      const num = obj[`${base}_numeric`];
      const litQual = QUAL_CHARS.find((q) => lit.trim().startsWith(q));
      if (litQual && num !== undefined && num !== null)
        add(`${path}.${base}_numeric`, 'incorrect_value', 'major', `Literal "${lit}" is qualified, so the numeric field must be empty (found ${num}).`);
      const flat = (t) => String(t ?? '').replace(/\s+/g, '');
      const qualOk = qual !== undefined && qual !== null && flat(qual).startsWith(litQual) && flat(lit).startsWith(flat(qual));   // '<' or '<LOQ' for '< LOQ'
      if (litQual && qual !== undefined && !qualOk)
        add(`${path}.${base}_qualifier`, 'incomplete_extraction', 'critical', `Literal "${lit}" has qualifier "${litQual}" but the qualifier field is "${qual}".`);
      // qualifier lost: the evidence shows a symbol right before the number, the literal does not
      if (!litQual && obj.exact_evidence && /^[0-9.]+$/.test(lit.trim())) {
        const esc = lit.trim().replace('.', '\\.');
        const m = String(obj.exact_evidence).match(new RegExp(`([><≥≤])\\s*${esc}(?![0-9])`));
        if (m) add(`${path}.${base}_qualifier`, 'incomplete_extraction', 'critical',
          `Evidence shows "${m[1]}${lit}" but the extracted value has no qualifier.`, { d2d_value: lit, pdf_evidence: obj.exact_evidence });
      }
    }

    // 3d. evidence existence on the cited page (piece by piece, so table rows work)
    if (obj.evidence_status === 'Reported') {
      if (!obj.exact_evidence || !obj.pdf_page) { add(path, 'unsupported_value', 'major', 'Status is Reported but page or quote is missing.'); continue; }
      const cited = citedPages(obj.pdf_page);
      const bad = cited.filter((p) => p < 1 || p > N);
      if (bad.length) add(`${path}.pdf_page`, 'evidence_mismatch', 'major', `Cited page(s) ${bad.join(', ')} do not exist (document has ${N} pages).`);
      const pieces = String(obj.exact_evidence).split(/\||\n/).map(norm).filter((p) => p.length > 0);
      const onPages = (pgs) => pieces.filter((pc) => !pgs.some((p) => pageHas(p, pc)));
      const missing = onPages(cited.filter((p) => p >= 1 && p <= N));
      if (missing.length) {
        const elsewhere = [];
        for (let p = 1; p <= N; p++) if (onPages([p]).length === 0) elsewhere.push(p);
        const distinctive = squash(pieces.join(' ')).length >= 20 && elsewhere.length <= 3;   // short or common text ("0.43", "Negative Control | A | 10") is found on many pages by chance
        if (cited.some((p) => unreadSet.has(p))) ocrUnverified.push(path);   // the cited page could not be read at all: the citation cannot be checked
        else if (elsewhere.length && distinctive) add(`${path}.pdf_page`, 'evidence_mismatch', 'major',
          `Quote not on cited page ${obj.pdf_page}; found on page ${elsewhere.join(', ')}.`, { pdf_evidence: obj.exact_evidence });
        else if (cited.some((p) => uncertainSet.has(p)) || (!cited.length && uncertainSet.size)) ocrUnverified.push(path);   // page read by OCR: the quote may be a reading difference
        else if (elsewhere.length) add(`${path}.pdf_page`, 'evidence_mismatch', 'major', `Quote not found on cited page ${obj.pdf_page}.`, { pdf_evidence: obj.exact_evidence });
        else add(path, 'unsupported_value', 'critical', `Quote not found anywhere in the PDF text: "${missing[0]}".`, { pdf_evidence: obj.exact_evidence });
      }
    }
  }

  // ---------- 4. Completion control honesty
  const cc = R.completion_control;
  if (cc && cc.referential_integrity_status === 'Reported' && brokenRefs > 0)
    add('completion_control.referential_integrity_status', 'incorrect_value', 'major',
      `D2D declared referential integrity "Reported" but ${brokenRefs} broken reference(s) were found.`);

  return { findings, records_checked: records.length, ocrUnverified };
}



// ===================== n8n Code node: Stage 1 =====================
const input = $input.first().json;
let pages = input.text;
if (!Array.isArray(pages)) pages = String(pages ?? '').split('\f');
pages = pages.map((p) => String(p ?? ''));
const scannedPages = input.scanned_pages || [];
const ocrPages = input.ocr_pages || [];
const uncertainPages = input.uncertain_pages || ocrPages;
const readReasons = input.read_reasons || {};
const toRead = input.pages_to_read || scannedPages;
let d2d = input.d2d;
if (typeof d2d === 'string') d2d = JSON.parse(d2d);
if (Array.isArray(d2d) && d2d.length === 1) d2d = d2d[0];

const inputControl = [];
const totalChars = pages.join('').replace(/\s/g, '').length;
if (pages.length === 0 || totalChars < 200)
  inputControl.push({ check: 'pdf_readable', result: 'FAIL', detail: scannedPages.length ? `The PDF is scanned and OCR did not return text${input.ocr_detail ? ': ' + input.ocr_detail : ''}. Check the OCR model and credential.` : 'The PDF has no extractable text.' });
else inputControl.push({ check: 'pdf_readable', result: 'PASS', detail: `${pages.length} pages, ${totalChars} characters of text.` });
if (toRead.length) {
  const LABEL = { scanned: 'no text layer (scan)', unreadable_text: 'text layer unreadable', quote_not_in_text: 'D2D quotes text that is not in the text layer (image, photo or figure)' };
  const groups = {};
  toRead.forEach((p) => { const r = readReasons[p] || 'scanned'; (groups[r] = groups[r] || []).push(p); });
  const why = Object.entries(groups).map(([r, ps]) => `${LABEL[r] || r}: page ${ps.join(', ')}`).join('; ');
  inputControl.push({ check: 'ocr', result: input.ocr_status === 'done' ? 'PASS' : 'WARN',
    detail: `${toRead.length} of ${pages.length} pages could not be read as text and were sent to OCR (${why}). ` +
      (input.ocr_status === 'done' ? 'On these pages small reading differences are not counted as D2D errors.'
        : `OCR ${input.ocr_status}${input.ocr_detail ? ': ' + input.ocr_detail : ''}. Quotes on pages OCR could not read go to review.`) });
}

if (!toRead.length && input.page_choice_note) inputControl.push({ check: 'ocr', result: 'WARN', detail: input.page_choice_note });

if (!$('Normalize Uploaded Files').first().json.d2d_schema_text)
  inputControl.push({ check: 'schema', result: 'WARN', detail: 'No D2D schema or prompt was uploaded. Fields with a defined vocabulary or format rule (picklists, "numeric only when unqualified", sequence within category, page format) are judged by their name only, which causes false defects. Upload the schema or prompt for a reliable result.' });

const R = (d2d && d2d.response) || d2d || {};
if (!R || typeof R !== 'object' || Object.keys(R).length === 0)
  inputControl.push({ check: 'json_structure', result: 'FAIL', detail: 'The JSON has no "response" content.' });
else inputControl.push({ check: 'json_structure', result: 'PASS', detail: `Top-level blocks: ${Object.keys(R).join(', ')}` });

// Same-study check: identifiers declared in the JSON must appear in the PDF text (works for any field names)
const fullText = pages.join(' ').normalize('NFKC').replace(/\s+/g, ' ').toLowerCase();
// (squash is defined with the OCR helpers above)
const fullSquash = squash(fullText);
const ID_KEY = /(report_?(number|no)|study_?(number|no|code)|^studyid$|^study_title$|^title$)/i;
const D2D_KEY = /^(?=.*[A-Za-z])([A-Za-z]{1,8}\d{0,3}[-_])*[A-Za-z]{0,8}\d{1,3}$/;
const ids = [];
(function scan(o, depth) {
  if (!o || typeof o !== 'object' || depth > 3) return;
  for (const [k, v] of Object.entries(o)) {
    if (typeof v === 'string' && ID_KEY.test(k) && v.trim().length >= 4 && !D2D_KEY.test(v.trim()) && !/^SOURCE_/.test(v)) ids.push([k, v.trim()]);
    else if (v && typeof v === 'object' && !Array.isArray(v)) scan(v, depth + 1);
  }
})(R, 0);
const idResults = ids.slice(0, 6).map(([label, v]) => ({ label, value: v, found: fullText.includes(v.replace(/\s+/g, ' ').toLowerCase()) || fullSquash.includes(squash(v)) }));
// back-up check when no identifier field exists: how many longer text values of the JSON appear in the PDF
const texts = [];
(function collect(o) { if (Array.isArray(o)) o.forEach(collect); else if (o && typeof o === 'object') Object.values(o).forEach(collect); else if (typeof o === 'string' && o.trim().length >= 12 && texts.length < 60) texts.push(o.trim()); })(R);
const textHit = texts.length ? texts.filter((t) => fullSquash.includes(squash(t.slice(0, 40)))).length / texts.length : null;
if (idResults.length && idResults.every((r) => r.found))
  inputControl.push({ check: 'same_study', result: 'PASS', detail: idResults.map((r) => `${r.label} found in PDF`).join('; ') });
else if (idResults.length && !idResults.some((r) => r.found))
  inputControl.push({ check: 'same_study', result: 'FAIL', detail: idResults.map((r) => `${r.label} "${r.value}" NOT found in PDF`).join('; ') });
else if (idResults.length)
  inputControl.push({ check: 'same_study', result: 'WARN', detail: idResults.map((r) => `${r.label} "${r.value}" ${r.found ? 'found' : 'NOT found'} in PDF`).join('; ') });
else if (textHit !== null && textHit < 0.2)
  inputControl.push({ check: 'same_study', result: 'WARN', detail: `No identifier field; only ${Math.round(textHit * 100)}% of the JSON text values appear in the PDF. Check that the PDF and JSON are the same study.` });
else inputControl.push({ check: 'same_study', result: 'WARN', detail: `No identifier field to confirm the study${textHit !== null ? `; ${Math.round(textHit * 100)}% of the JSON text values appear in the PDF` : ''}.` });

const blocked = inputControl.some((c) => c.result === 'FAIL' && c.check !== 'same_study') ;
const { findings, records_checked, ocrUnverified = [] } = blocked ? { findings: [], records_checked: 0 } : runRuleChecks(d2d, pages, ocrPages, uncertainPages);

const count = (arr, key) => arr.reduce((acc, f) => { acc[f[key]] = (acc[f[key]] || 0) + 1; return acc; }, {});
const recordsWithIssues = new Set(findings.map((f) => f.field_path.replace(/\.[^.\[]+$/, '').replace(/\.pdf_page$/, ''))).size;
const sameStudyFail = inputControl.some((c) => c.check === 'same_study' && c.result === 'FAIL');
const decision = blocked ? 'STOPPED - input problem'
  : sameStudyFail ? 'STOPPED - PDF and JSON may be different studies'
  : findings.some((f) => f.severity === 'critical') ? 'FAIL'
  : findings.length ? 'NEEDS REVIEW' : 'PASS';

const report = {
  stage: 'Stage 1 - Rule-based checks (no AI)',
  generated_at: new Date().toISOString(),
  files: { pdf: $('Normalize Uploaded Files').first().json.pdf_file_name, d2d_json: $('Normalize Uploaded Files').first().json.json_file_name, d2d_schema: $('Normalize Uploaded Files').first().json.d2d_schema_file || null },
  input_control: inputControl,
  summary: {
    decision,
    records_checked,
    records_with_issues: recordsWithIssues,
    records_without_rule_issues_pct: records_checked ? Math.round(1000 * (records_checked - recordsWithIssues) / records_checked) / 10 : 0,
    findings_total: findings.length,
    findings_by_status: count(findings, 'validation_status'),
    findings_by_severity: count(findings, 'severity'),
    pages_read_by_ocr: ocrPages,
    pages_sent_to_ocr: Object.fromEntries(toRead.map((p) => [p, readReasons[p] || 'scanned'])),
    quotes_on_scanned_pages_to_review: ocrUnverified.length,
  },
  findings,
};
const nf = $('Normalize Uploaded Files').first().json;
if (ocrUnverified.length) report.quotes_on_scanned_pages_to_review = ocrUnverified;
return [{ json: { report, pages, ocr_pages: ocrPages, uncertain_pages: uncertainPages, d2d, d2d_schema_text: nf.d2d_schema_text || null, stage1_findings: findings, run_ai_confirmation: nf.run_ai_confirmation } }];
