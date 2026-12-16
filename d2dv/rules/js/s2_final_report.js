// ===================== n8n Code node: Check AI Evidence & Build Final Report (Stage 2) =====================
// Every field of the D2D output gets exactly ONE final verdict (the field list comes from "Build Review Units").
// 1) Fields checked by code: own IDs, exact_evidence, completion_control.
// 2) Fields checked by the AI: every AI quote must really exist in the PDF text (checked here, without AI).
//    A field the AI skipped is NOT dropped: it goes to human review.
// 3) Stage 1 rule findings are merged in. Severity and the final decision come from fixed rules, never from the AI.
const trig = $('When Called by Stage 1').first().json;
const pages = (trig.pages || []).map((p) => String(p ?? ''));
const stage1 = trig.stage1_findings || [];
const stage1Report = trig.report || {};
let d2d = trig.d2d;
if (typeof d2d === 'string') d2d = JSON.parse(d2d);
if (Array.isArray(d2d) && d2d.length === 1) d2d = d2d[0];
const R = (d2d && d2d.response) || d2d || {};
const units = $('Build Review Units').all().map((x) => x.json);
const aiItems = $input.all().map((x) => x.json);
const runInfo = (units[0] && units[0].run_info) || {};
const aliases = runInfo.aliases || {};
const PAGE_KEYS = /^(pdf_page|page|pages|page_number|source_page|page_start|page_end)$/i;
const QUOTE_KEYS = /^(exact_evidence|source_text|evidence_text|evidence_quote|supporting_text|quote|verbatim_text)$/i;
const OVERRIDING_RULES = ['broken_reference', 'structural_error', 'not_in_allowed_values', 'page_mismatch', 'missing_link'];
// file / run information that is not a study fact (change here for other D2D prompts)
const PROCESS_KEYS = /^(file_name|filename|source_file|source_file_name|extracted_at|extraction_date|extractor|extractor_version|schema_version)$/i;

const TAXONOMY = ['correct', 'missing_extraction', 'incorrect_value', 'incomplete_extraction', 'wrong_mapping',
  'unsupported_value', 'evidence_mismatch', 'conflicting_pdf_evidence', 'unverifiable', 'not_applicable'];
const DEFECT_STATUSES = ['missing_extraction', 'incorrect_value', 'incomplete_extraction', 'wrong_mapping', 'unsupported_value', 'evidence_mismatch'];
// paths whose errors are critical (results); change here for other D2D prompts
const CRITICAL_PATHS = /(derived_endpoints|measured_concentrations|biological_observations|concentration_representations|observations|EffectConc|EffectLevel|ConfInterval|DoseResponse|(^|\.)cl\.|ObservedValue)/i;
const SEV_RANK = { none: 0, minor: 1, review: 1, major: 2, critical: 3 };
const N = pages.length;
const norm = (t) => String(t ?? '').normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase();
const pageTexts = pages.map(norm);
const isEmpty = (v) => v === null || v === undefined || v === '' || (Array.isArray(v) && v.length === 0) || (typeof v === 'object' && !Array.isArray(v) && Object.keys(v).length === 0);
const familyOf = (p) => (p ? p.split(/[.\[]/)[0] : '(document level)');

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

const ocrSet = new Set(trig.ocr_pages || []);                       // pages read by OCR
const uncertainSet = new Set(trig.uncertain_pages || trig.ocr_pages || []);   // pages where a missing quote may be a reading problem
const folded = pages.map((t, i) => (ocrSet.has(i + 1) ? ocrFold(t) : null));
const pageHas = (p, pc) => (pageTexts[p - 1] || '').includes(pc) || (ocrSet.has(p) && nearIncludes(folded[p - 1], pc));
const ocrNote = (pgs) => ` (page ${pgs.join(', ')} was read by OCR)`;

// ---------- quote check (piece by piece, so table rows work)
function quoteFound(quote, pagesToTry) {
  const pieces = String(quote ?? '').split(/\||\n|\.\.\.|…/).map(norm).filter((p) => p.length > 0);
  if (pieces.length === 0) return { ok: false, where: [] };
  const allOn = (p) => pieces.every((pc) => pageHas(p, pc));
  const valid = (pagesToTry || []).filter((p) => p >= 1 && p <= N);
  const tried = valid.filter((p) => allOn(p));
  if (tried.length) return { ok: true, where: tried, onCited: true };
  // quote spread over several cited pages (e.g. pdf_page "1; 3"): every piece on one of the cited pages
  if (valid.length > 1 && pieces.every((pc) => valid.some((p) => pageHas(p, pc)))) return { ok: true, where: valid, onCited: true };
  const where = [];
  for (let p = 1; p <= N; p++) if (allOn(p)) where.push(p);
  if (where.length) return { ok: true, where, onCited: false };
  // D2D often joins the lines of one table cell with ', ' or ' / ' ('5, 12', '0 / 48'): split those too
  const fine = [...new Set(String(quote ?? '').split(/\||\n|\.\.\.|…|;|,\s|\s\/\s/).map(norm).filter((p) => p.length > 0))];
  if (valid.some((p) => fine.every((pc) => pageHas(p, pc)))) return { ok: true, where: valid.filter((p) => fine.every((pc) => pageHas(p, pc))), onCited: true };
  // short pieces (numbers like '6', '48') are on many pages and cannot prove where a quote is: decide on the distinctive ones
  const distinct = fine.filter((pc) => pc.replace(/[^a-z0-9]/g, '').length >= 4);
  if (valid.length && distinct.length && distinct.every((pc) => valid.some((p) => pageHas(p, pc)))) return { ok: true, where: valid, onCited: true };
  if (valid.length && !distinct.length && fine.every((pc) => valid.some((p) => pageHas(p, pc)))) return { ok: true, where: valid, onCited: true };
  for (let p = 1; p <= N; p++) if (fine.every((pc) => pageHas(p, pc))) where.push(p);
  if (where.length) return { ok: true, where, onCited: false };
  const piecePages = fine.map((pc) => { for (const p of valid) if (pageHas(p, pc)) return p; for (let p = 1; p <= N; p++) if (pageHas(p, pc)) return p; return null; });
  if (piecePages.every((p) => p !== null)) return { ok: true, where: [...new Set(piecePages)], onCited: piecePages.some((p) => valid.includes(p)) && distinct.length === 0 };
  return { ok: false, where: [] };
}

// ---------- fixed severity table (rules, not AI)
function severityFor(status, path, field) {
  const critical = CRITICAL_PATHS.test(path || '') || /qualifier|basis|unit|confidence|result/i.test(field || '');
  if (['incorrect_value', 'incomplete_extraction', 'wrong_mapping', 'unsupported_value', 'missing_extraction'].includes(status)) return critical ? 'critical' : 'major';
  return 'major';
}
const worse = (a, b) => ((SEV_RANK[a] || 0) >= (SEV_RANK[b] || 0) ? a : b);

// ---------- field inventory (the denominator)
const inventory = [];
const byPath = {};
for (const u of units) for (const f of u.inventory || []) { inventory.push(f); byPath[f.field_path] = f; }
const ownerFields = {};
for (const f of inventory) (ownerFields[f.owner] = ownerFields[f.owner] || {})[f.field] = f.value;

// ---------- Stage 1 findings -> field paths
function resolve(path) {
  if (byPath[path]) return path;
  for (const [a, c] of Object.entries(aliases)) if (path === a || path.startsWith(a + '.') || path.startsWith(a + '[')) { const p = c + path.slice(a.length); if (byPath[p]) return p; path = p; break; }
  if (byPath[path]) return path;
  if (/_qualifier$/.test(path) && byPath[path.replace(/_qualifier$/, '_literal')]) return path.replace(/_qualifier$/, '_literal');
  if (ownerFields[path]) {                                       // record-level finding: it is about the evidence
    if (byPath[`${path}.exact_evidence`]) return `${path}.exact_evidence`;
    if (byPath[`${path}.pdf_page`]) return `${path}.pdf_page`;
  }
  return null;
}
const s1ByField = {};
const s1Unmapped = [];
for (const f of stage1) { const p = resolve(f.field_path); if (p) (s1ByField[p] = s1ByField[p] || []).push(f); else s1Unmapped.push(f); }
const s1Sev = (list) => list.reduce((s, f) => worse(s, f.severity === 'minor' ? 'major' : f.severity), 'none');
const s1Text = (list) => list.map((f) => f.reason).join(' ');
const ruleType = (list) => { const t = (list.find((x) => OVERRIDING_RULES.includes(x.validation_status)) || list[0] || {}).validation_status; return t === 'page_mismatch' ? 'evidence_mismatch' : t === 'missing_link' ? 'missing_extraction' : t === 'broken_reference' ? 'wrong_mapping' : t || 'incorrect_value'; };
for (const f of inventory) for (const rf of f.rule_findings || []) (s1ByField[f.field_path] = s1ByField[f.field_path] || []).push({ ...rf, field_path: f.field_path });
const brokenRefs = stage1.filter((f) => f.validation_status === 'broken_reference').length + inventory.filter((f) => (f.rule_findings || []).some((x) => x.validation_status === 'broken_reference')).length;
const parentVals = {};
for (const f of inventory) { const par = f.field_path.replace(/\.[^.]+$/, ''); (parentVals[par] = parentVals[par] || {})[f.field_path.split('.').pop()] = f.value; }
const pagesFromValue = (v) => { const out = []; const s = String(v ?? '').replace(/\s*(of|\/)\s*\d+\s*(pages?)?/gi, ''); for (const part of s.split(/[;,&]|\band\b/i)) { const m = part.match(/(\d+)\s*(?:[–-]|to)\s*(\d+)/i); if (m) { for (let p = +m[1]; p <= +m[2] && p - m[1] < 30; p++) out.push(p); continue; } const n = part.match(/\d+/); if (n) out.push(+n[0]); } return out; };   // '42 of 60' -> 42; '1 and 29' -> 1, 29; '13-15' -> 13, 14, 15
function citedFor(f) {                                            // page cited next to the quote, else by its record
  const sib = parentVals[f.field_path.replace(/\.[^.]+$/, '')] || {};
  for (const [k, v] of Object.entries(sib)) if (PAGE_KEYS.test(k) && !isEmpty(v)) return { pages: pagesFromValue(v), raw: v };
  for (const [k, v] of Object.entries(ownerFields[f.owner] || {})) if (PAGE_KEYS.test(k.split('.').pop()) && !isEmpty(v)) return { pages: pagesFromValue(v), raw: v };
  return { pages: [], raw: null };
}

const results = [];
function push(f, final, severity, extra) {
  results.push({ field_path: f.field_path, record_family: familyOf(f.field_path), checked_by: f.checked_by, d2d_value: f.value ?? null,
    final_result: final, severity: final === 'confirmed_defect' ? severity : final === 'needs_human_review' ? 'review' : 'none',
    ai_status: null, pdf_value: null, pdf_page: null, pdf_quote: null, quote_verified: null, explanation: '', decision_basis: '', ...extra });
}

// ---------- 1) fields checked by code
for (const f of inventory.filter((x) => x.checked_by === 'rule')) {
  const s1 = s1ByField[f.field_path] || [];
  const last = f.field_path.split('.').pop();
  if (f.own_id) {
    if (isEmpty(f.value)) push(f, 'confirmed_defect', 'major', { ai_status: 'missing_extraction', explanation: 'The record has no ID.', decision_basis: 'Rule: own ID' });
    else if (f.duplicate_id) push(f, 'confirmed_defect', 'major', { ai_status: 'wrong_mapping', explanation: `ID ${f.value} is used by more than one record.`, decision_basis: 'Rule: own ID must be unique' });
    else if (s1.length) push(f, 'confirmed_defect', s1Sev(s1), { explanation: s1Text(s1), decision_basis: 'Stage 1 rule (deterministic)' });
    else push(f, 'confirmed_correct', 'none', { explanation: 'ID present and unique.', decision_basis: 'Rule: own ID' });
  } else if (QUOTE_KEYS.test(last)) {
    const rec = parentVals[f.field_path.replace(/\.[^.]+$/, '')] || ownerFields[f.owner] || {};
    const cit = citedFor(f);
    if (isEmpty(f.value)) {
      if (rec.evidence_status === 'Reported' || s1.length) push(f, 'confirmed_defect', worse('major', s1Sev(s1)), { ai_status: 'missing_extraction', explanation: 'Status is Reported but there is no evidence quote.', decision_basis: 'Rule: evidence quote' });
      else push(f, 'not_applicable', 'none', { explanation: `No quote, and evidence_status is "${rec.evidence_status ?? 'empty'}".`, decision_basis: 'Rule: evidence quote' });
    } else {
      const q = quoteFound(f.value, cit.pages);
      if (q.ok && (q.onCited || !cit.pages.length)) push(f, 'confirmed_correct', 'none', { pdf_page: q.where[0], pdf_quote: f.value, quote_verified: true, explanation: cit.pages.length ? 'Quote found on the cited page.' : 'Quote found in the PDF (no page cited).', decision_basis: 'Rule: evidence quote' });
      else if (q.ok && cit.pages.some((p) => uncertainSet.has(p) && !ocrSet.has(p))) push(f, 'needs_human_review', 'review', { pdf_quote: f.value, quote_verified: false, explanation: `The quote text appears on page ${q.where.join(', ')}, but the cited page ${cit.raw} could not be read (OCR), so the citation cannot be checked.`, decision_basis: 'Cited page could not be read (OCR)' });
      else if (q.ok) {
        // the quote text is right, only the cited page is wrong: count ONE defect, on the page field when it exists
        const par = f.field_path.replace(/\.[^.]+$/, '');
        const pageField = inventory.find((x) => x.field_path.startsWith(par + '.') && x.field_path.slice(par.length + 1).indexOf('.') < 0 && PAGE_KEYS.test(x.field_path.split('.').pop()));
        const why = `Cited page ${cit.raw ?? '(none)'} is wrong: the quote is on page ${q.where.join(', ')}.`;
        if (pageField && pageField.checked_by === 'ai') {
          (s1ByField[pageField.field_path] = s1ByField[pageField.field_path] || []).push({ field_path: pageField.field_path, validation_status: 'page_mismatch', severity: 'major', reason: why });
          push(f, 'confirmed_correct', 'none', { pdf_page: q.where[0], pdf_quote: f.value, quote_verified: true, explanation: `Quote text found in the PDF (page ${q.where.join(', ')}). The wrong page number is reported on ${pageField.field}.`, decision_basis: 'Rule: evidence quote' });
        } else push(f, 'confirmed_defect', 'major', { ai_status: 'evidence_mismatch', pdf_page: q.where[0], pdf_quote: f.value, quote_verified: true, explanation: why, decision_basis: 'Rule: evidence quote' });
      }
      else if (cit.pages.some((p) => uncertainSet.has(p)) || (!cit.pages.length && uncertainSet.size)) push(f, 'needs_human_review', 'review', { pdf_quote: f.value, quote_verified: false, explanation: `Quote not found in the OCR text${cit.pages.length ? ' of page ' + cit.pages.join(', ') : ''}. Compare the quote with the page.`, decision_basis: 'Quote on a page read by OCR (OCR text may differ)' });
      else push(f, 'confirmed_defect', 'critical', { ai_status: 'unsupported_value', pdf_quote: f.value, quote_verified: false, explanation: 'Quote not found anywhere in the PDF text.', decision_basis: 'Rule: evidence quote' });
    }
  } else {                                                          // process blocks: D2D's own declarations
    const key = f.field;
    if (s1.length) push(f, 'confirmed_defect', s1Sev(s1), { ai_status: 'incorrect_value', explanation: s1Text(s1), decision_basis: 'Stage 1 rule (deterministic)' });
    else if (key === 'referential_integrity_status') {
      if ((f.value === 'Reported') === (brokenRefs === 0)) push(f, 'confirmed_correct', 'none', { explanation: `Consistent with the rule check (${brokenRefs} broken references).`, decision_basis: 'Rule: completion control' });
      else push(f, 'needs_human_review', 'review', { explanation: `D2D declared "${f.value}" but the rule check found no broken reference.`, decision_basis: 'Rule: completion control' });
    } else if (key === 'unmapped_content_summary') {
      const ids = (R.unmapped_content || []).map((x) => x && x.residual_id).filter(Boolean);
      const txt = String(f.value ?? '');
      const ok = ids.length === 0 ? /none/i.test(txt) : ids.every((id) => txt.includes(id));
      if (ok) push(f, 'confirmed_correct', 'none', { explanation: 'Matches the unmapped_content list.', decision_basis: 'Rule: completion control' });
      else push(f, 'confirmed_defect', 'major', { ai_status: 'incorrect_value', explanation: `Summary does not match the unmapped_content list (${ids.join(', ') || 'empty'}).`, decision_basis: 'Rule: completion control' });
    } else if (key === 'issues_summary' && brokenRefs > 0 && (isEmpty(f.value) || /none/i.test(String(f.value)))) {
      push(f, 'confirmed_defect', 'major', { ai_status: 'incorrect_value', explanation: `Says "${f.value}" but ${brokenRefs} broken reference(s) exist.`, decision_basis: 'Rule: completion control' });
    } else push(f, 'not_applicable', 'none', { explanation: 'D2D process declaration, not a study fact: it cannot be checked against the PDF. No inconsistency found with the rest of the output.', decision_basis: 'Rule: process block' });
  }
}

// ---------- 2) fields checked by the AI
const aiErrors = [];
const aiExtra = [];
const STATUS_RANK = (s) => (DEFECT_STATUSES.includes(s) ? 3 : ['unverifiable', 'conflicting_pdf_evidence'].includes(s) ? 2 : s === 'correct' ? 1 : 0);
units.forEach((u, i) => {
  const aiFields = (u.inventory || []).filter((f) => f.checked_by === 'ai');
  const ai = aiItems[i] || {};
  const out = ai.output || ai;
  const verdicts = Array.isArray(out.field_verdicts) ? out.field_verdicts : null;
  if (!verdicts && aiFields.length) aiErrors.push({ record_path: u.record_path, problem: ai.error ? String(ai.error.message || ai.error) : 'AI returned no usable verdicts' });
  // index the AI verdicts by field name (worst verdict wins if a field is repeated)
  const vmap = {};
  const names = new Set(aiFields.map((f) => f.field));
  const lower = {}; aiFields.forEach((f) => { lower[f.field.toLowerCase()] = f.field; });
  for (const v of verdicts || []) {
    let name = String(v.field ?? '').trim().replace(/^\d+\.\s*/, '').replace(/^field:\s*/i, '').replace(/\s*(=|\n\s*value:).*$/s, '').trim();
    if (u.owner_path && name.startsWith(u.owner_path + '.')) name = name.slice(u.owner_path.length + 1);
    if (!names.has(name) && lower[name.toLowerCase()]) name = lower[name.toLowerCase()];
    if (!names.has(name)) { aiExtra.push(`${u.record_path} :: ${v.field}`); continue; }
    if (!vmap[name] || STATUS_RANK(v.status) > STATUS_RANK(vmap[name].status)) vmap[name] = v;
  }
  for (const f of aiFields) {
    const s1 = s1ByField[f.field_path] || [];
    const v = vmap[f.field];
    if (PROCESS_KEYS.test(f.field.split('.').pop()) && !s1.length) { push(f, 'not_applicable', 'none', { explanation: 'File or run information, not a study fact: not checked against the PDF.', decision_basis: 'Rule: process field' }); continue; }
    if (!v) {
      if (s1.length) push(f, 'confirmed_defect', s1Sev(s1), { explanation: s1Text(s1), decision_basis: verdicts ? 'Rule (deterministic); AI gave no verdict for this field' : 'Rule (deterministic); AI step failed for this record' });
      else push(f, 'needs_human_review', 'review', { explanation: verdicts ? 'The AI returned no verdict for this field.' : 'The AI step failed for this record.', decision_basis: verdicts ? 'Coverage: no AI verdict' : 'Coverage: AI step failed' });
      continue;
    }
    const status = TAXONOMY.includes(v.status) ? v.status : 'unverifiable';
    const q = v.pdf_quote ? quoteFound(v.pdf_quote, [Number(v.pdf_page)]) : { ok: false, where: [] };
    const base = { ai_status: status, pdf_value: v.pdf_value ?? null, pdf_page: q.where.length ? q.where[0] : (v.pdf_page ?? null), pdf_quote: v.pdf_quote ?? null, quote_verified: v.pdf_quote ? q.ok : null, explanation: v.explanation ?? '' };
    const empty = isEmpty(f.value);
    const sevAI = severityFor(status, f.field_path, f.field);
    const evPages = q.where.length ? q.where : (Number(v.pdf_page) ? [Number(v.pdf_page)] : (u.pages_provided || []));
    const onScan = evPages.length > 0 && evPages.every((p) => ocrSet.has(p));
    const show = (x) => (x === null || x === undefined ? '' : Array.isArray(x) ? x.join('; ') : String(x));
    if (status === 'not_applicable') {
      if (s1.length) push(f, 'confirmed_defect', s1Sev(s1), { ...base, decision_basis: 'Rule (deterministic); AI said not applicable' });
      else if (empty) push(f, 'not_applicable', 'none', { ...base, decision_basis: 'AI: not applicable to this study (field empty)' });
      else push(f, 'needs_human_review', 'review', { ...base, decision_basis: 'AI said not applicable, but the field has a value' });
    } else if (status === 'correct') {
      if (s1.some((x) => OVERRIDING_RULES.includes(x.validation_status))) push(f, 'confirmed_defect', s1Sev(s1), { ...base, ai_status: ruleType(s1), explanation: `Rule: ${s1Text(s1)} | AI had said: ${base.explanation}`, decision_basis: 'Rule (deterministic: broken link, wrong page, structure or value not allowed by the schema); overrides the AI' });
      else if (s1.length) push(f, 'needs_human_review', 'review', { ...base, explanation: `${base.explanation} | Stage 1: ${s1Text(s1)}`, decision_basis: `AI says correct, Stage 1 rules disagree (${s1.map((x) => x.validation_status).join(', ')})` });
      else if (q.ok) push(f, 'confirmed_correct', 'none', { ...base, decision_basis: 'AI says correct and its quote was found in the PDF' });
      else if (empty) push(f, 'confirmed_correct', 'none', { ...base, empty_field_accepted: true, decision_basis: 'Field is empty and the AI found nothing in the PDF for it (absence cannot be proven by a quote)' });
      else push(f, 'needs_human_review', 'review', { ...base, decision_basis: 'AI says correct, but its supporting quote was not found in the PDF text' });
    } else if (['unverifiable', 'conflicting_pdf_evidence'].includes(status)) {
      if (s1.length) push(f, 'confirmed_defect', s1Sev(s1), { ...base, decision_basis: `Rule (deterministic); AI: ${status}` });
      else push(f, 'needs_human_review', 'review', { ...base, decision_basis: `AI: ${status}` });
    } else if (status === 'unsupported_value') {
      const lit = norm(Array.isArray(f.value) ? f.value.join(' ') : f.value);
      const pagesWith = lit.length >= 2 ? pageTexts.map((t, k) => (pageHas(k + 1, lit) ? k + 1 : 0)).filter(Boolean) : [];
      const unseen = pagesWith.filter((p) => !(u.pages_provided || []).includes(p));
      // only extracted text/number fields can be confirmed absent by a text search; IDs and categories are D2D's own words
      const textField = !/_ids?$/i.test(f.field) && !f.allowed && /(literal|numeric|value|name|title|number|text|unit|description|summary|date)$/i.test(f.field.split('.').pop());
      if (s1.length) push(f, 'confirmed_defect', worse(sevAI, s1Sev(s1)), { ...base, decision_basis: 'AI and rules both found no support in the PDF' });
      else if (!empty && !pagesWith.length && textField) push(f, 'confirmed_defect', sevAI, { ...base, decision_basis: 'AI says the value is not in the PDF; code confirmed the value text appears nowhere in the PDF' });
      else if (!empty && unseen.length) push(f, 'needs_human_review', 'review', { ...base, decision_basis: 'AI says the value is not supported, but the value text appears on pages the AI did not read', explanation: `${base.explanation} | Value text found on page ${unseen.join(', ')}.` });
      else push(f, 'needs_human_review', 'review', { ...base, decision_basis: textField ? 'AI says the value is not supported, but the value text does appear in the PDF' : 'AI says the value is not supported; ID or category field, cannot be confirmed by text search' });
    } else if (onScan && status !== 'missing_extraction' && !s1.length && ocrExplainable(f.value, v.pdf_value)) {
      push(f, 'needs_human_review', 'review', { ...base, explanation: `${base.explanation} | Page ${evPages.join(', ')} was read by OCR: "${show(f.value)}" vs "${show(v.pdf_value)}" may be a reading difference. Check the page.`, decision_basis: 'Possible OCR reading difference' });
    } else {
      if (onScan) base.explanation = `${base.explanation}${ocrNote(evPages)}`;
      if (q.ok) push(f, 'confirmed_defect', worse(sevAI, s1Sev(s1)), { ...base, decision_basis: s1.length ? 'AI defect with verified quote, also flagged by rules' : 'AI defect with verified quote' });
      else if (s1.length) push(f, 'confirmed_defect', worse(sevAI, s1Sev(s1)), { ...base, decision_basis: 'AI quote not verified, but rules flag the same field' });
      else push(f, 'needs_human_review', 'review', { ...base, decision_basis: 'AI reports a defect, but its quote was not found in the PDF text' });
    }
  }
});

// ---------- 2b) consistency: the AI judged the SAME value in the SAME place differently (e.g. 28 'defect' and 21 'correct'
// for one table header). One of the two answers is wrong and code cannot tell which, so the whole group goes to review.
{
  const groups = {};
  for (const r of results) {
    if (r.checked_by !== 'ai' || /rule/i.test(r.decision_basis || '') || (!/^AI /.test(r.decision_basis || '') && !/^Field is empty/.test(r.decision_basis || ''))) continue;
    if (!['confirmed_correct', 'confirmed_defect'].includes(r.final_result)) continue;
    const par = r.field_path.replace(/\.[^.]+$/, '');
    const field = r.field_path.split('.').pop();
    const fam = r.field_path.replace(/\[[^\]]*\]/g, '[]');
    const page = (parentVals[par] || {}).pdf_page ?? '';
    const key = `${fam}||${JSON.stringify(r.d2d_value ?? null)}||${page}`;
    (groups[key] = groups[key] || []).push(r);
  }
  for (const g of Object.values(groups)) {
    const nd = g.filter((r) => r.final_result === 'confirmed_defect').length, nc = g.length - nd;
    if (g.length < 3 || !nd || !nc) continue;
    const sample = g.find((r) => r.final_result === 'confirmed_defect');
    // a small minority (under 20%) is most likely the AI's slip: only the minority goes to review, the majority stands
    const minority = Math.min(nd, nc) < 0.2 * g.length ? (nd < nc ? 'confirmed_defect' : 'confirmed_correct') : null;
    for (const r of g) {
      if (minority && r.final_result !== minority) continue;
      r.explanation = `The AI judged this same value ${nd} time(s) as a defect and ${nc} time(s) as correct in identical records. ${minority ? 'This one is in the minority: check it.' : `Decide once for all ${g.length}.`} Defect reason given: ${sample.explanation}`;
      r.final_result = 'needs_human_review'; r.severity = 'review';
      r.decision_basis = 'AI gave different verdicts for the same value (decide once for the group)';
    }
  }
}

// keep the output order of the D2D JSON
const order = {}; inventory.forEach((f, i) => { order[f.field_path] = i; });
results.sort((a, b) => order[a.field_path] - order[b.field_path]);

// ---------- metrics (denominator = every field in the D2D output)
const total = inventory.length;
const pct = (n, d = total) => (d ? Math.round(1000 * n / d) / 10 : 0);
const by = (k) => results.filter((r) => r.final_result === k);
const correct = by('confirmed_correct'), defects = by('confirmed_defect'), review = by('needs_human_review'), na = by('not_applicable');
const applicable = total - na.length;
const count = (arr, key) => arr.reduce((acc, r) => { const k = r[key] ?? 'rule'; acc[k] = (acc[k] || 0) + 1; return acc; }, {});
const byFamily = {};
for (const r of results) {
  const f = (byFamily[r.record_family] = byFamily[r.record_family] || { fields: 0, correct: 0, defects: 0, review: 0, not_applicable: 0 });
  f.fields++; f[{ confirmed_correct: 'correct', confirmed_defect: 'defects', needs_human_review: 'review', not_applicable: 'not_applicable' }[r.final_result]]++;
}
for (const f of Object.values(byFamily)) f.correct_pct = pct(f.correct, f.fields);

const aiUnits = units.filter((u) => u.n_fields_for_ai > 0).length;
const aiFailedAll = aiUnits > 0 && aiErrors.length === aiUnits;
const baseDecision = (defects.some((r) => r.severity === 'critical') || s1Unmapped.some((f) => f.severity === 'critical')) ? 'FAIL'
  : (defects.length || review.length || s1Unmapped.length) ? 'NEEDS REVIEW' : 'PASS';
const decision = aiFailedAll ? `INCOMPLETE - AI step failed for all ${aiUnits} records (check model and credential). Result so far: ${baseDecision}`
  : aiErrors.length ? `${baseDecision} - WARNING: AI step failed for ${aiErrors.length} of ${aiUnits} records`
  : baseDecision;

const report = {
  stage: 'Final - Stage 1 rules + Stage 2 AI confirmation',
  generated_at: new Date().toISOString(),
  files: stage1Report.files,
  input_control: stage1Report.input_control,
  summary: {
    decision,
    fields_in_d2d_output: total,
    fields_with_final_verdict: results.length,
    coverage_pct: pct(results.length),
    checked_by_ai: inventory.filter((f) => f.checked_by === 'ai').length,
    checked_by_rules: inventory.filter((f) => f.checked_by === 'rule').length,
    confirmed_correct: correct.length, confirmed_correct_pct: pct(correct.length),
    of_which_empty_fields_accepted: correct.filter((r) => r.empty_field_accepted).length,
    confirmed_defects: defects.length, confirmed_defects_pct: pct(defects.length),
    needs_human_review: review.length, needs_human_review_pct: pct(review.length),
    not_applicable: na.length, not_applicable_pct: pct(na.length),
    correct_pct_of_applicable_fields: pct(correct.length, applicable),
    defects_by_type: count(defects, 'ai_status'),
    defects_by_severity: count(defects, 'severity'),
    review_reasons: count(review, 'decision_basis'),
    by_record_family: byFamily,
    records_sent_to_ai: aiUnits,
    schema_provided: runInfo.schema_provided || 'none',
    output_fields_with_schema_definition: runInfo.output_fields_with_definition || 0,
    schema_fields_absent_from_output: (runInfo.schema_fields_absent_from_output || []).length,
    units_with_truncated_pdf_context: units.filter((u) => u.context_truncated).length,
    pages_read_by_ocr: [...ocrSet].sort((a, b) => a - b),
    ai_errors: aiErrors.length,
    not_counted: 'D2D run information (metadata block) is not counted. Schema fields that are absent from the output are listed separately and not counted.',
  },
  confirmed_defects: defects,
  human_review_queue: review,
  not_applicable_fields: na.map((r) => ({ field_path: r.field_path, d2d_value: r.d2d_value, reason: r.explanation || r.decision_basis })),
  confirmed_correct_fields: correct.map((r) => ({ field_path: r.field_path, d2d_value: r.d2d_value, pdf_page: r.pdf_page, pdf_quote: r.pdf_quote, basis: r.decision_basis })),
  field_by_field: results.map((r) => ({ field_path: r.field_path, d2d_value: r.d2d_value, final_result: r.final_result, severity: r.severity, checked_by: r.checked_by })),
  stage1_report: stage1Report.summary,
  stage1_findings_not_matched_to_a_field: s1Unmapped,
  ai_verdicts_for_unknown_fields: aiExtra,
  schema_fields_absent_from_output: runInfo.schema_fields_absent_from_output || [],
  ai_errors: aiErrors,
};
return [{ json: { report } }];
