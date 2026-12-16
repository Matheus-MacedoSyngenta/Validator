// Puts the OCR text into the page texts.
// Scanned or unreadable pages: the OCR text REPLACES the text layer. Pages with text inside images: it is ADDED after it.
// Runs after OCR (one answer per call), or directly when no page needed OCR.
const calls = $('Find Pages to Read').all().map((x) => x.json);
const base = calls[0];
const pages = base.text.slice();
const reasons = base.read_reasons || {};
const toRead = base.pages_to_read || [];
const ocr_pages = [], problems = [];
const MARK = '[PAGE READ BY OCR - text read from the page image, small character errors are possible]\n';
const put = (pageNo, text) => {
  text = String(text ?? '').replace(/!\[[^\]]*\]\([^)]*\)/g, '').trim();
  if (!pageNo || !text || !toRead.includes(pageNo) || ocr_pages.includes(pageNo)) return;
  const replace = reasons[pageNo] === 'scanned' || reasons[pageNo] === 'unreadable_text';
  pages[pageNo - 1] = replace ? MARK + text : pages[pageNo - 1].trimEnd() + '\n\n' + MARK + text;
  ocr_pages.push(pageNo);
};
if (toRead.length && base.needs_ocr) {
  $input.all().forEach((it, i) => {
    const resp = it.json || {};
    const asked = (calls[i] && calls[i].ocr_pages_requested) || [];
    if (resp.error) { problems.push(String(resp.error.message || resp.error.description || JSON.stringify(resp.error)).slice(0, 200)); return; }
    if (Array.isArray(resp.pages) && resp.pages.length && resp.pages[0].markdown !== undefined) {      // Mistral OCR answer
      const byIndex = resp.pages.every((g) => asked.includes(Number(g.index) + 1));
      resp.pages.forEach((g, k) => put(byIndex ? Number(g.index) + 1 : asked[k], g.markdown));
      return;
    }
    let content = resp.choices && resp.choices[0] && resp.choices[0].message ? resp.choices[0].message.content : null;   // vision model answer
    if (Array.isArray(content)) content = content.map((c) => c.text || '').join('');
    if (typeof content !== 'string') { problems.push('Unexpected answer for page ' + asked.join(', ') + '.'); return; }
    content = content.replace(/^\s*```[a-z]*\s*/i, '').replace(/```\s*$/, '');
    // plain text with "=== PAGE n ===" lines; even a cut-off answer keeps the pages that are complete
    const parts = content.split(/^[ \t]*=+\s*PAGE\s+(\d+)\s*=+[ \t]*$/gim);
    if (parts.length >= 3) {
      const got = [];
      for (let k = 1; k + 1 < parts.length; k += 2) got.push([Number(parts[k]), parts[k + 1]]);
      if (resp.choices[0].finish_reason === 'length') got.pop();               // the last page of a cut-off answer is incomplete
      const byNumber = got.every(([n]) => asked.includes(n));
      got.forEach(([n, t], k) => put(byNumber ? n : asked[k], t));
      const cut = resp.choices[0].finish_reason === 'length' ? asked.filter((p) => !got.some(([n]) => n === p)) : [];
      if (cut.length) problems.push('Answer cut off before page ' + cut.join(', ') + '.');
      return;
    }
    let parsed = null;                                                        // older JSON answers are still accepted
    try { parsed = JSON.parse(content); } catch (e) { parsed = null; }
    const list = parsed && Array.isArray(parsed.pages) ? parsed.pages : null;
    if (!list) { if (asked.length === 1) put(asked[0], content); else problems.push('Answer for page ' + asked.join(', ') + ' was not in the expected format.'); return; }
    const byNumber = list.every((g) => asked.includes(Number(g.page)));
    list.forEach((g, k) => put(byNumber ? Number(g.page) : asked[k], g.text ?? g.markdown));
  });
}
const missing = toRead.filter((p) => !ocr_pages.includes(p));
// pages where a quote that is not found may be a reading problem, not a D2D error: scans and unreadable text that
// were read, and EVERY page that should have been read but was not
const uncertain_pages = toRead.filter((p) => reasons[p] === 'scanned' || reasons[p] === 'unreadable_text' || !ocr_pages.includes(p));
const ocr_status = !toRead.length ? 'not needed' : !ocr_pages.length ? 'failed' : missing.length ? 'partial' : 'done';
const detail = [base.page_choice_note, base.ocr_skipped, (base.ocr_not_sent || []).length ? `Too many pages for OCR in n8n; not sent: page ${base.ocr_not_sent.join(', ')}.` : '',
  missing.length && !base.ocr_skipped ? `No OCR text for page ${missing.join(', ')}.` : '', ...problems.slice(0, 3)].filter(Boolean).join(' ');
const { pdf_data_url, ocr_body, ocr_url, ocr_pages_requested, ocr_not_sent, needs_ocr, ocr_skipped, ...keep } = base;
return [{ json: { ...keep, text: pages, ocr_pages: ocr_pages.sort((a, b) => a - b), uncertain_pages, ocr_status, ocr_detail: detail } }];
