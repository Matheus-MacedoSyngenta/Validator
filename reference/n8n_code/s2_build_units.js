// ===================== n8n Code node: Build Review Units (Stage 2) =====================
// Works with ANY D2D output, whatever its fields are called.
// 1) Lists EVERY field of the D2D output, including empty ones. This list is the denominator of the report.
// 2) If the D2D schema/prompt was uploaded, attaches to each field its definition and its allowed values.
// 3) Decides who checks each field: code (own IDs, evidence quotes, process blocks, allowed values, broken links)
//    or the AI (everything else).
// 4) Groups the fields into review units (one record / one list item / one section, max 40 fields each)
//    and finds the PDF pages each unit needs: the pages it cites, or else the pages where its values appear.
// ---------- settings (change here if a D2D prompt uses other names) ----------
const PROCESS_BLOCKS = /^(completion_control|extraction|extraction_metadata|metadata|schema_version|extensions|run_info)$/;
const SENTINELS = ['not applicable', 'not reported', 'composite', 'n/a', 'none'];
const PAGE_KEYS = /^(pdf_page|page|pages|page_number|source_page|page_start|page_end)$/i;
const QUOTE_KEYS = /^(exact_evidence|source_text|evidence_text|evidence_quote|supporting_text|quote|verbatim_text)$/i;
const OUTPUT_KEY = /^(?=.*[A-Za-z])([A-Za-z]{1,8}\d{0,3}[-_])*[A-Za-z]{0,8}\d{1,3}$/;   // looks like an ID made by D2D (GRP-01, MATERIAL_1, R1-T1)
const MAX_FIELDS_PER_UNIT = 40;
const MAX_CONTEXT_CHARS = 120000;
const MAX_DEF_CHARS = 700;

const input = $input.first().json;
const pages = (input.pages || []).map((p) => String(p ?? ''));
let d2d = input.d2d;
if (typeof d2d === 'string') d2d = JSON.parse(d2d);
if (Array.isArray(d2d) && d2d.length === 1) d2d = d2d[0];
const R = (d2d && d2d.response) || d2d || {};
const N = pages.length;
const norm = (t) => String(t ?? '').normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase();
const pageTexts = pages.map(norm);
const isPrim = (v) => v === null || typeof v !== 'object';
const isEmpty = (v) => v === null || v === undefined || v === '' || (Array.isArray(v) && v.length === 0) || (typeof v === 'object' && v !== null && !Array.isArray(v) && Object.keys(v).length === 0);
const EVIDENCE_ONLY = /^(evidence_status|pdf_page|page|pages|page_number|source_page|page_start|page_end|section|table_or_figure|source_location|source_representation|exact_evidence|source_text|evidence_text|evidence_quote|supporting_text|quote|verbatim_text|confidence)$/i;
// a record carries evidence fields AND content of its own; an object holding only evidence (e.g. "provenance") belongs to its parent
const isRecord = (o) => o && typeof o === 'object' && !Array.isArray(o) && Object.keys(o).some((k) => k === 'evidence_status' || QUOTE_KEYS.test(k)) && Object.keys(o).some((k) => !EVIDENCE_ONLY.test(k));
const normPath = (p) => p.replace(/\[[^\]]*\]/g, '[]').replace(/^\./, '');

// ---------- 1) the D2D schema / prompt (optional)
const defs = {};                  // normalized path -> { definition, allowed }
let schemaKind = 'none';
let instructionsExcerpt = '';
const schemaText = input.d2d_schema_text;
if (schemaText) {
  let schema = null;
  try { schema = JSON.parse(schemaText); } catch (e) { schema = null; }
  const cleanDef = (d) => String(d || '')
    .replace(/Possible values:?[\s\S]*$/i, '')
    .replace(/(IUCLID Data Type-specific Definition|Path-specific Definition|Certain Path Elements-specific Definition):?/gi, ' ')
    .replace(/Ensure that for each individual[^.]*\./gi, ' ')
    .replace(/\s+/g, ' ').trim().slice(0, MAX_DEF_CHARS);
  const allowedOf = (n) => {
    if (Array.isArray(n.enum)) return n.enum.map(String);
    const d = String(n.description || '');
    let m = d.match(/Possible values:?\s*\[([^\]]*)\]/i);
    if (m) return [...m[1].matchAll(/'([^']*)'|"([^"]*)"/g)].map((x) => x[1] ?? x[2]);
    m = d.match(/Possible values:?\s*([\s\S]*)$/i);
    if (m) return m[1].split(/;\s*Value:\s*/i).map((s) => s.replace(/^Value:\s*/i, '').trim()).filter(Boolean);
    return null;
  };
  const walkSchema = (n, p) => {
    if (!n || typeof n !== 'object') return;
    if (n.properties) { for (const [k, v] of Object.entries(n.properties)) walkSchema(v, p ? `${p}.${k}` : k); if (p) defs[p] = { definition: cleanDef(n.description), allowed: null, container: true }; return; }
    if (n.items) { const it = Array.isArray(n.items) ? n.items[0] : n.items; if (it && (it.properties || it.items)) { walkSchema(it, `${p}[]`); return; } defs[p] = { definition: cleanDef(n.description || (it && it.description)), allowed: allowedOf(it || {}) || allowedOf(n) }; return; }
    defs[p] = { definition: cleanDef(n.description), allowed: allowedOf(n) };
  };
  if (schema && (schema.properties || schema.$schema)) {
    schemaKind = 'json_schema';
    const root = schema.properties && schema.properties.response && !R.response ? schema.properties.response : schema;
    walkSchema(root, '');
  } else { schemaKind = 'text_prompt'; instructionsExcerpt = String(schemaText).slice(0, 4000); }
}

// ---------- 2) every field of the output
const fields = [];
const objs = {};                  // owner path -> object (for context)
const aliases = {};
const ownIds = {};
const ownIdsByKey = {};      // "<id field>=<value>" -> records (duplicates are checked per ID field)
const ownIdKeys = new Set();
function leaf(path, value, owner, extra = {}) {
  fields.push({ field_path: path, owner, field: owner ? path.slice(owner.length + 1) : path, value, ...extra });
}
function walk(node, path, owner, ownerKind, isArrayEl) {
  if (Array.isArray(node)) {
    if (node.length === 0 || node.every(isPrim)) return leaf(path, node, owner);
    const used = new Set();
    node.forEach((v, i) => {
      if (isPrim(v)) return leaf(`${path}[${i}]`, v, owner);
      const k0 = Object.keys(v)[0];
      let label = k0 && /_id$/i.test(k0) && typeof v[k0] === 'string' && v[k0] ? v[k0] : String(i);
      if (used.has(label)) label = `${label}~${i}`;
      used.add(label);
      const p = `${path}[${label}]`;
      aliases[`${path}[${i}]`] = p;
      walk(v, p, owner, ownerKind, true);
    });
    return;
  }
  if (Object.keys(node).length === 0) return leaf(path, node, owner);
  const rec = isRecord(node) && !/\.cells\[/.test(path);
  const depth = path ? path.replace(/\[[^\]]*\]/g, '').split('.').length : 0;
  let own = owner, kind = ownerKind;
  const evidenceOnly = Object.keys(node).every((k) => EVIDENCE_ONLY.test(k));
  if (path && evidenceOnly && owner) { /* evidence block: stays with its parent */ }
  else if (path && (rec || isArrayEl)) { own = path; kind = rec ? 'record' : 'item'; }
  else if (path && (owner === '' || (ownerKind === 'block' && depth === 2))) { own = path; kind = 'block'; }
  if (own === path) objs[path] = node;
  const k0 = Object.keys(node)[0];
  for (const [k, v] of Object.entries(node)) {
    const p = path ? `${path}.${k}` : k;
    if (!isPrim(v)) { walk(v, p, own, kind, false); continue; }
    const isOwnId = (rec || isArrayEl) && k === k0 && /_id$/i.test(k);
    if (isOwnId && typeof v === 'string' && v) { (ownIds[v] = ownIds[v] || []).push(path); ownIdKeys.add(k.toLowerCase()); const kv = k.toLowerCase() + '=' + v; (ownIdsByKey[kv] = ownIdsByKey[kv] || []).push(path); }
    leaf(p, v, own, isOwnId ? { own_id: true } : {});
  }
}
walk(R, '', '', 'root', false);

// ---------- 3) who checks each field + rule findings (allowed values, broken links)
const parentVals = {};
for (const f of fields) { const par = f.field_path.replace(/\.[^.]+$/, ''); (parentVals[par] = parentVals[par] || {})[f.field_path.split('.').pop()] = f.value; }
for (const f of fields) {
  const top = f.field_path.split(/[.\[]/)[0];
  const key = f.field_path.split('.').pop().replace(/\[\d+\]$/, '');
  const d = defs[normPath(f.field_path)] || defs[normPath(f.field_path).replace(/\[\]$/, '')];
  if (d && !d.container) { f.definition = d.definition || null; f.allowed = d.allowed && d.allowed.length ? d.allowed : null; }
  f.rule_findings = [];
  if (f.own_id) f.checked_by = 'rule';
  else if (QUOTE_KEYS.test(key)) f.checked_by = 'rule';
  else if (PROCESS_BLOCKS.test(top)) f.checked_by = 'rule';
  else f.checked_by = 'ai';
  if (f.own_id && (ownIdsByKey[key.toLowerCase() + '=' + f.value] || []).length > 1) f.duplicate_id = true;   // same ID twice in the SAME ID field
  // allowed values (from the schema): deterministic
  if (f.allowed && !isEmpty(f.value) && typeof f.value !== 'boolean') {
    const vals = Array.isArray(f.value) ? f.value : [f.value];
    const bad = vals.filter((v) => !f.allowed.includes(String(v).trim()));
    if (bad.length) f.rule_findings.push({ validation_status: 'not_in_allowed_values', severity: 'major',
      reason: `Value ${bad.map((b) => JSON.stringify(b)).join(', ')} is not one of the values allowed by the schema.` });
  }
  // broken links: a *_id / *_ids field pointing to an ID that no record in this output has
  const base = key.toLowerCase().replace(/_ids$/, '_id');
  if (!f.own_id && /_ids?$/i.test(key) && ownIdKeys.has(base) && !isEmpty(f.value)) {
    const ids = (Array.isArray(f.value) ? f.value : String(f.value).split(';')).map((s) => String(s).trim()).filter(Boolean);
    const missing = ids.filter((id) => !SENTINELS.includes(id.toLowerCase()) && !ownIds[id]);
    if (missing.length) f.rule_findings.push({ validation_status: 'broken_reference', severity: 'major', reason: `${missing.map((m) => `"${m}"`).join(', ')} does not exist in this output.` });
  }
}

// ---------- 4) pages each unit needs
const pagesFromValue = (v) => { const out = []; const s = String(v ?? '').replace(/\s*(of|\/)\s*\d+\s*(pages?)?/gi, ''); for (const part of s.split(/[;,&]|\band\b/i)) { const m = part.match(/(\d+)\s*(?:[–-]|to)\s*(\d+)/i); if (m) { for (let p = +m[1]; p <= +m[2] && p - m[1] < 30; p++) out.push(p); continue; } const n = part.match(/\d+/); if (n) out.push(+n[0]); } return out.filter((n) => n >= 1 && n <= N); };   // '42 of 60' -> 42; '1 and 29' -> 1, 29; '13-15' -> 13, 14, 15
function locate(unitFields) {
  const cited = [];
  for (const f of unitFields) if (PAGE_KEYS.test(f.field_path.split('.').pop())) cited.push(...pagesFromValue(f.value));
  let core = [...new Set(cited)];
  let how = 'cited pages';
  if (!core.length) {                                            // no page cited: look for the values in the PDF text
    const probes = [];
    for (const f of unitFields) {
      if (f.own_id || isEmpty(f.value) || typeof f.value === 'boolean' || PAGE_KEYS.test(f.field_path.split('.').pop())) continue;
      const s = norm(Array.isArray(f.value) ? f.value.join(' ') : f.value);
      if (OUTPUT_KEY.test(s) && !/\s/.test(s)) continue;
      if (f.allowed) continue;                                    // picklist words are D2D's vocabulary, not PDF text
      if (s.length > 80) s.split(/[.;\n]/).map((x) => x.trim()).filter((x) => x.length >= 20).slice(0, 5).forEach((x) => probes.push(x));
      else if (s.length >= 3 || /\d/.test(s)) probes.push(s);
    }
    const score = pageTexts.map((t) => probes.reduce((a, pr) => a + (t.includes(pr) ? Math.min(pr.length, 40) : 0), 0));
    const max = Math.max(0, ...score);
    if (max > 0) { core = score.map((s, i) => [s, i + 1]).filter(([s]) => s >= max * 0.5).sort((a, b) => b[0] - a[0]).slice(0, 4).map(([, p]) => p); how = 'pages where its values appear'; }
  }
  if (!core.length) return { pages: Array.from({ length: N }, (_, i) => i + 1), how: 'whole document (no page cited, values not found in the text)' };
  const set = new Set();
  core.forEach((p) => [p - 1, p, p + 1].forEach((q) => { if (q >= 1 && q <= N) set.add(q); }));
  return { pages: [...set].sort((a, b) => a - b), how };
}

// ---------- 5) units (max MAX_FIELDS_PER_UNIT AI fields each)
const strip = (o) => { const r = {}; for (const [k, v] of Object.entries(o || {})) if (isPrim(v) || (Array.isArray(v) && v.every(isPrim)) || k === 'cells') r[k] = v; return r; };
const show = (v) => (v === null ? 'null' : JSON.stringify(v));
const owners = [...new Set(fields.map((f) => f.owner))];
const units = [];
for (const owner of owners) {
  const all = fields.filter((f) => f.owner === owner);
  const ai = all.filter((f) => f.checked_by === 'ai');
  const rule = all.filter((f) => f.checked_by !== 'ai');
  const chunks = [];
  for (let s = 0; s < Math.max(ai.length, 1); s += MAX_FIELDS_PER_UNIT) chunks.push(ai.slice(s, s + MAX_FIELDS_PER_UNIT));
  chunks.forEach((chunk, ci) => {
    const loc = chunk.length ? locate(all) : { pages: [], how: 'no AI fields' };
    let context = loc.pages.map((p) => `=== PDF PAGE ${p} ===\n${pages[p - 1]}`).join('\n\n');
    const truncated = context.length > MAX_CONTEXT_CHARS;
    if (truncated) context = context.slice(0, MAX_CONTEXT_CHARS) + '\n[... truncated ...]';
    const linked = {};
    for (const f of chunk) {
      if (!/_ids?$/i.test(f.field_path.split('.').pop()) || isEmpty(f.value)) continue;
      for (const id of (Array.isArray(f.value) ? f.value : String(f.value).split(';')).map((s) => String(s).trim()).filter(Boolean)) {
        if (SENTINELS.includes(id.toLowerCase())) { linked[id] = 'sentinel value: no link'; continue; }
        const target = (ownIds[id] || [])[0];
        if (target) linked[id] = strip(objs[target] || {});
        else if (ownIdKeys.has(f.field_path.split('.').pop().toLowerCase().replace(/_ids$/, '_id'))) linked[id] = 'NOT FOUND in this output';
      }
    }
    const fieldText = (f, n) => [`${n + 1}. field: ${f.field}`, `   value: ${show(f.value)}`,
      f.definition ? `   definition: ${f.definition}` : null,
      f.allowed ? `   allowed values: ${f.allowed.slice(0, 40).join(' | ')}${f.allowed.length > 40 ? ` (+${f.allowed.length - 40} more)` : ''}` : null].filter(Boolean).join('\n');
    units.push({ json: {
      unit_index: units.length,
      record_path: (owner || '(document level)') + (chunks.length > 1 ? ` (part ${ci + 1}/${chunks.length})` : ''),
      owner_path: owner,
      record_family: owner ? owner.split(/[.\[]/)[0] : '(document level)',
      record_json: JSON.stringify(objs[owner] ? strip(objs[owner]) : Object.fromEntries(all.filter((f) => isPrim(f.value)).map((f) => [f.field, f.value])), null, 2).slice(0, 20000),
      linked_records_json: Object.keys(linked).length ? JSON.stringify(linked, null, 2) : '(none)',
      fields_to_check: chunk.map((f) => f.field),
      fields_list_text: chunk.length ? chunk.map(fieldText).join('\n') : '(none - return an empty field_verdicts list)',
      n_fields_for_ai: chunk.length,
      inventory: ci === 0 ? [...rule, ...chunk] : chunk,
      pages_provided: loc.pages,
      page_selection: loc.how,
      context_truncated: truncated,
      page_context: context,
      total_pages: N,
      instructions_excerpt: instructionsExcerpt || '(none)',
    } });
  });
}

// ---------- 6) run-level information, carried on the first unit
const outputPaths = new Set(fields.map((f) => normPath(f.field_path)));
const schemaLeaves = Object.entries(defs).filter(([, d]) => !d.container).map(([p]) => p);
const absent = schemaLeaves.filter((p) => ![...outputPaths].some((o) => o === p || o.startsWith(p + '[') || o.startsWith(p + '.')));
if (units.length) units[0].json.run_info = {
  aliases,
  schema_provided: schemaKind,
  schema_fields: schemaLeaves.length,
  output_fields_with_definition: fields.filter((f) => f.definition || f.allowed).length,
  schema_fields_absent_from_output: absent,
};
return units;
