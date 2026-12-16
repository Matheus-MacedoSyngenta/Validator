// Finds the pages the text model CANNOT read and sends only those to OCR (a vision model reading the page image).
// A page goes to OCR when: (1) it has no text layer (scan), (2) its text layer is unreadable (broken font, garbage
// characters, letters spaced out), or (3) D2D quotes text from it that the text layer does not contain (photo, image
// of a table, figure, stamp...). Every other page is read as text only, which saves cost.
// ---------- settings ----------
const MIN_CHARS_PER_PAGE = 60;                          // fewer letters/digits than this = scanned page
const PORTKEY_URL = 'https://portkey.syngenta.com/v1';        // your Portkey address (same as in the Portkey credential of the model)
const OCR_ENGINE = 'vision-model';                       // 'vision-model' (Gemini, GPT... reads the PDF) or 'mistral-ocr'
const OCR_MODEL = '@vertex-ai/gemini-3.5-flash';         // exact model name from the Portkey Model Catalog (Gemini, or a GPT model your key may use)
const PAGES_PER_CALL = 3;                                // vision model: pages transcribed per call (dense tables need room in the answer)
const MAX_CALLS = 40;                                    // more pages than PAGES_PER_CALL x MAX_CALLS are not sent (the report says so)
const MAX_ANSWER_TOKENS = 24000;                         // room for the transcription of PAGES_PER_CALL dense pages
const MAX_PDF_MB = 18;                                   // larger PDFs are not sent (the report says so)
const PAGE_KEYS = /^(pdf_page|page|pages|page_number|source_page|page_start|page_end)$/i;
const QUOTE_KEYS = /^(exact_evidence|source_text|evidence_text|evidence_quote|supporting_text|quote|verbatim_text)$/i;

const OCR_INSTRUCTIONS = [
  'You are an OCR engine. Transcribe ALL text visible on the requested pages of the attached PDF exactly as printed, including text inside photos, images, scanned tables, figures, stamps and handwriting.',
  'Rules:',
  '- Copy every character, number, symbol (<, >, <=, >=, +/-, micro) and unit exactly. Do not correct, translate, summarise, reorder or complete anything.',
  '- Keep the reading order of the page.',
  '- Write tables as Markdown tables: one table row per line, cells separated by " | ".',
  '- Write [illegible] for text you cannot read. Do not describe pictures or logos.',
  '- Some pages are rotated (for example landscape tables): read them in their correct orientation.',
  '- Page numbers mean the position of the page in the PDF file (first page = 1), not the number printed on the page.',
  'Answer in plain text, not JSON. Start each requested page with its own line "=== PAGE <number> ===" and write that page\'s transcription below it. Write nothing else.',
].join('\n');

const J = $input.first().json;
let pages = J.text;
if (!Array.isArray(pages)) pages = String(pages ?? '').split('\f');
pages = pages.map((p) => String(p ?? ''));
const N = pages.length;
const reasons = {};                                      // page number -> why it is read
const setReason = (p, r) => { if (p >= 1 && p <= N && !reasons[p]) reasons[p] = r; };

// (1) scanned: no text layer
const alnum = (t) => (t.match(/[A-Za-z0-9]/g) || []).length;
pages.forEach((t, i) => { if (alnum(t) < MIN_CHARS_PER_PAGE) setReason(i + 1, 'scanned'); });

// (2) unreadable text layer
function unreadable(t) {
  const s = t.replace(/\s+/g, ' ').trim();
  if (s.length < 80) return false;
  const bad = (s.match(/\(cid:\d+\)|[�-\u0000-\u0008\u000E-\u001F]/g) || []).length;
  if (bad / s.length > 0.03) return true;                                   // broken font / garbage characters
  const toks = s.split(' ');
  if (s.length / toks.length > 25) return true;                              // words glued together, no spaces
  const singles = toks.filter((w) => /^[A-Za-zÀ-ÿ]$/.test(w)).length;
  if (toks.length >= 40 && singles / toks.length > 0.45) return true;        // l e t t e r s  s p a c e d  o u t
  const words = toks.filter((w) => /^[A-Za-zÀ-ÿ]{4,}$/.test(w));
  if (words.length >= 20 && words.filter((w) => !/[aeiouyà-öù-ü]/i.test(w)).length / words.length > 0.3) return true;   // letters replaced by others
  return false;
}
pages.forEach((t, i) => { if (unreadable(t)) setReason(i + 1, 'unreadable_text'); });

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

// (3) D2D quotes text that the text layer of the cited page (and of every other page) does not contain
const norm = (t) => String(t ?? '').normalize('NFKC').replace(/\s+/g, ' ').trim().toLowerCase();
const pageTexts = pages.map(norm);
let d2d = J.d2d, d2dNote = '';
try {                                                    // the D2D JSON travels with the PDF as a file; read it here
  if (d2d === undefined) d2d = JSON.parse((await this.helpers.getBinaryDataBuffer(0, 'json')).toString('utf8').replace(/^\uFEFF/, ''));
  else if (typeof d2d === 'string') d2d = JSON.parse(d2d);
} catch (e) { d2d = null; d2dNote = 'D2D quotes were not used to choose OCR pages (the D2D file could not be read at this step).'; }
if (Array.isArray(d2d) && d2d.length === 1) d2d = d2d[0];
let quotesChecked = 0;
(function walk(o) {
  if (Array.isArray(o)) { o.forEach(walk); return; }
  if (!o || typeof o !== 'object') return;
  const keys = Object.keys(o);
  const qk = keys.find((k) => QUOTE_KEYS.test(k) && typeof o[k] === 'string' && o[k].trim());
  const pk = keys.find((k) => PAGE_KEYS.test(k) && o[k] !== null && o[k] !== '');
  if (qk && pk && (o.evidence_status === undefined || o.evidence_status === 'Reported')) {
    const cited = citedPages(o[pk]).filter((n) => n >= 1 && n <= N);
    const pieces = String(o[qk]).split(/\||\n|\.\.\.|…/).map(norm).filter((p) => p.length > 0);
    if (cited.length && pieces.length) {
      quotesChecked++;
      const allOn = (p) => pieces.every((pc) => pageTexts[p - 1].includes(pc));
      let found = false;
      for (let p = 1; p <= N && !found; p++) found = allOn(p);
      if (!found) cited.forEach((p) => setReason(p, 'quote_not_in_text'));
    }
  }
  Object.values(o).forEach(walk);
})(d2d && d2d.response ? d2d.response : d2d);

const toRead = Object.keys(reasons).map(Number).sort((a, b) => a - b);
const scanned = toRead.filter((p) => reasons[p] === 'scanned');
const base = { ...J, text: pages, page_choice_note: d2dNote, scanned_pages: scanned, pages_to_read: toRead, read_reasons: reasons, quotes_checked_for_reading: quotesChecked, ocr_engine: OCR_ENGINE, ocr_model: OCR_MODEL };
if (!toRead.length) return [{ json: { ...base, needs_ocr: false } }];

let buf;
try { buf = await this.helpers.getBinaryDataBuffer(0, 'pdf'); }
catch (e) { return [{ json: { ...base, needs_ocr: false, ocr_skipped: 'The PDF file did not reach the OCR step, so no page was read with OCR.' } }]; }
const mb = buf.length / 1048576;
if (mb > MAX_PDF_MB) return [{ json: { ...base, needs_ocr: false, ocr_skipped: `PDF is ${mb.toFixed(1)} MB, above the ${MAX_PDF_MB} MB limit for OCR in n8n.` } }];
const pdfDataUrl = 'data:application/pdf;base64,' + buf.toString('base64');   // kept ONCE, on the first item; the HTTP node puts it in each request

let jobs;
if (OCR_ENGINE === 'mistral-ocr') {
  jobs = [{ pages: toRead, url: PORTKEY_URL + '/ocr',
    body: { model: OCR_MODEL, document: { type: 'document_url', document_url: '__PDF_DATA_URL__' }, pages: toRead.map((p) => p - 1) } }];
} else {
  const groups = [];
  for (let i = 0; i < toRead.length && groups.length < MAX_CALLS; i += PAGES_PER_CALL) groups.push(toRead.slice(i, i + PAGES_PER_CALL));
  // Gemini receives the PDF as image_url; GPT and other models receive it as a file
  const isGemini = /gemini/i.test(OCR_MODEL);
  const pdfPart = isGemini ? { type: 'image_url', image_url: { url: '__PDF_DATA_URL__' } }
    : { type: 'file', file: { filename: 'study.pdf', file_data: '__PDF_DATA_URL__' } };
  jobs = groups.map((g) => ({ pages: g, url: PORTKEY_URL + '/chat/completions',
    body: { model: OCR_MODEL, ...(isGemini ? { temperature: 0 } : {}), max_tokens: MAX_ANSWER_TOKENS, messages: [
      { role: 'system', content: OCR_INSTRUCTIONS },
      { role: 'user', content: [
        { type: 'text', text: `Transcribe page${g.length > 1 ? 's' : ''} ${g.join(', ')} of the attached PDF (${N} pages in total).` },
        pdfPart ] } ] } }));
}
const notSent = toRead.filter((p) => !jobs.some((j) => j.pages.includes(p)));
return jobs.map((j, k) => ({ json: {
  ...(k === 0 ? { ...base, pdf_data_url: pdfDataUrl, ocr_not_sent: notSent } : {}),
  needs_ocr: true, ocr_url: j.url, ocr_pages_requested: j.pages, ocr_body: j.body,
} }));
