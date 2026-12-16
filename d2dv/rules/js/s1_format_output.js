// Checks the FORMAT of the D2D output and returns it ready for the system that receives it.
// - Already laid out field by field and complete: kept exactly as received (byte for byte).
// - Otherwise: laid out one field per line (keeping D2D's own order and indentation style) and, when a JSON Schema
//   was uploaded, the fields the schema defines but D2D left out are added as null. Fields not in the schema are kept.
// No value is ever changed: numbers and texts are copied character by character, and a final check compares every
// value with the original; if anything differs, the formatted file is not delivered.
var D2DFormat = (function () {
  // ---------- 1. read the JSON keeping every number and text exactly as written
  function parse(src) {
    var i = 0, s = src.replace(/^﻿/, '');
    function ws() { while (i < s.length && ' \t\r\n'.indexOf(s[i]) >= 0) i++; }
    function fail(m) { var line = s.slice(0, i).split('\n').length; throw new Error(m + ' (line ' + line + ')'); }
    function str() {
      var st = i; i++;
      while (i < s.length && s[i] !== '"') { if (s[i] === '\\') i++; i++; }
      if (i >= s.length) fail('A text value is not closed');
      i++; var raw = s.slice(st, i); return { t: 'raw', raw: raw, str: JSON.parse(raw) };
    }
    function val() {
      ws(); var c = s[i];
      if (c === '{') {
        i++; var e = []; ws();
        if (s[i] === '}') { i++; return { t: 'obj', e: e }; }
        for (;;) {
          ws(); if (s[i] !== '"') fail('Expected a field name');
          var k = str(); ws(); if (s[i] !== ':') fail('Expected ":" after a field name'); i++;
          e.push({ kraw: k.raw, k: k.str, v: val() }); ws();
          if (s[i] === ',') { i++; continue; } if (s[i] === '}') { i++; return { t: 'obj', e: e }; } fail('Expected "," or "}"');
        }
      }
      if (c === '[') {
        i++; var a = []; ws();
        if (s[i] === ']') { i++; return { t: 'arr', a: a }; }
        for (;;) { a.push(val()); ws(); if (s[i] === ',') { i++; continue; } if (s[i] === ']') { i++; return { t: 'arr', a: a }; } fail('Expected "," or "]"'); }
      }
      if (c === '"') return str();
      var m = /^(-?\d+(\.\d+)?([eE][+-]?\d+)?|true|false|null)/.exec(s.slice(i, i + 400));
      if (!m) fail('Unexpected character "' + (c || 'end of file') + '"');
      i += m[0].length; return { t: 'raw', raw: m[0] };
    }
    var root = val(); ws(); if (i < s.length) fail('Extra content after the end of the JSON');
    if (root.t === 'raw' && typeof root.str === 'string' && /^\s*[\[{]/.test(root.str)) return { root: parse(root.str).root, wasText: true };
    return { root: root, wasText: false };
  }

  // ---------- 2. write it back, one field per line
  var UNIT = '  ';
  function write(n, ind) {
    var pad = UNIT.repeat(ind + 1), end = UNIT.repeat(ind);
    if (n.t === 'raw') return n.raw;
    if (n.t === 'arr') return n.a.length ? '[\n' + n.a.map(function (x) { return pad + write(x, ind + 1); }).join(',\n') + '\n' + end + ']' : '[]';
    return n.e.length ? '{\n' + n.e.map(function (x) { return pad + x.kraw + ': ' + write(x.v, ind + 1); }).join(',\n') + '\n' + end + '}' : '{}';
  }

  // ---------- 3. schema helpers ($ref, allOf, anyOf/oneOf with null)
  function resolve(sc, rootSc, depth) {
    depth = depth || 0;
    if (!sc || typeof sc !== 'object' || depth > 20) return sc || {};
    if (sc.$ref && /^#\//.test(sc.$ref)) {
      var t = sc.$ref.slice(2).split('/').reduce(function (o, k) { return o && o[k.replace(/~1/g, '/').replace(/~0/g, '~')]; }, rootSc);
      return resolve(t, rootSc, depth + 1);
    }
    if (sc.allOf) { var m = { properties: {} }; sc.allOf.forEach(function (p) { p = resolve(p, rootSc, depth + 1); Object.assign(m.properties, p.properties || {}); if (p.items) m.items = p.items; }); return m; }
    var alt = sc.anyOf || sc.oneOf;
    if (alt) { var pick = alt.map(function (p) { return resolve(p, rootSc, depth + 1); }).find(function (p) { return p.properties || p.items; }); return pick || sc; }
    return sc;
  }

  // ---------- 4. format with the schema
  function format(text, schemaText, opt) {
    opt = Object.assign({ addMissing: true }, opt || {});
    var src0 = text.replace(/^\uFEFF/, '');
    var structured = /\n[ \t]+"/.test(src0);                       // already laid out one field per line
    var im = /\n([ \t]+)"/.exec(src0);
    UNIT = im ? (im[1][0] === '\t' ? '\t' : ' '.repeat(Math.min(im[1].length, 8))) : '  ';
    var p = parse(text), root = p.root, rootSc = null, notes = [], added = [], extra = [];
    if (p.wasText) notes.push('The file held the JSON as text inside quotes; it was unpacked.');
    if (schemaText) {
      try { rootSc = JSON.parse(schemaText); }
      catch (e) { var m = schemaText.indexOf('{'); try { rootSc = m >= 0 ? JSON.parse(schemaText.slice(m, schemaText.lastIndexOf('}') + 1)) : null; } catch (e2) { rootSc = null; } }
      if (!rootSc || !resolve(rootSc, rootSc).properties) { notes.push('The schema file is not a JSON Schema with fields; only the layout was fixed.'); rootSc = null; }
    }
    function walk(n, sc, path) {
      sc = resolve(sc, rootSc);
      if (n.t === 'arr') { var it = sc && sc.items; n.a = n.a.map(function (x, k) { return it ? walk(x, it, path + '[' + k + ']') : x; }); return n; }
      if (n.t !== 'obj' || !sc || !sc.properties) return n;
      var props = Object.keys(sc.properties), rank = {};
      props.forEach(function (k, i) { rank[k] = i; });
      var out = n.e.map(function (x) {                          // D2D's own order is kept
        if (rank[x.k] === undefined) { extra.push(path ? path + '.' + x.k : x.k); return x; }
        return { kraw: x.kraw, k: x.k, v: walk(x.v, sc.properties[x.k], path ? path + '.' + x.k : x.k) };
      });
      if (opt.addMissing) props.forEach(function (k) {
        if (out.some(function (x) { return x.k === k; })) return;
        var at = 0;                                                // after the last field that comes before it in the schema
        out.forEach(function (x, i) { if (rank[x.k] !== undefined && rank[x.k] < rank[k]) at = i + 1; });
        out.splice(at, 0, { kraw: JSON.stringify(k), k: k, v: { t: 'raw', raw: 'null' } });
        added.push(path ? path + '.' + k : k);
      });
      n.e = out; return n;
    }
    var target = 'whole file';
    if (rootSc) {
      var rs = resolve(rootSc, rootSc), keys = root.t === 'obj' ? root.e.map(function (x) { return x.k; }) : [];
      var hit = keys.filter(function (k) { return rs.properties[k]; }).length;
      var resp = root.t === 'obj' && root.e.find(function (x) { return x.k === 'response'; });
      if (resp && !rs.properties.response && hit === 0) { walk(resp.v, rootSc, ''); target = '"response" block'; }
      else walk(root, rootSc, '');
    }
    var unchanged = structured && !added.length && !p.wasText;
    var out = unchanged ? text : write(root, 0) + '\n';
    // ---------- 5. proof that no value changed: same data as the original once the added empty fields are removed
    var a = JSON.parse(p.wasText ? JSON.parse(text.replace(/^﻿/, '')) : text.replace(/^﻿/, ''));
    var b = JSON.parse(out), addedSet = {};
    added.forEach(function (x) { addedSet[x] = 1; });
    var base = target === '"response" block' ? function (x) { return x.response; } : function (x) { return x; };
    function same(x, y, path) {
      if (Array.isArray(x)) return Array.isArray(y) && x.length === y.length && x.every(function (v, k) { return same(v, y[k], path + '[' + k + ']'); });
      if (x && typeof x === 'object') {
        if (!y || typeof y !== 'object' || Array.isArray(y)) return false;
        var ky = Object.keys(y).filter(function (k) { return !(addedSet[path ? path + '.' + k : k] && y[k] === null && !(k in x)); });
        return Object.keys(x).length === ky.length && Object.keys(x).every(function (k) { return k in y && same(x[k], y[k], path ? path + '.' + k : k); });
      }
      return x === y;
    }
    var verified = target === '"response" block'
      ? same(Object.assign({}, a, { response: null }), Object.assign({}, b, { response: null }), '') && same(base(a), base(b), '')
      : same(a, b, '');
    if (!verified) throw new Error('Safety check failed: the formatted file would not hold the same values. Nothing was changed.');
    return { text: out, status: unchanged ? 'unchanged' : 'formatted', was_structured: structured, added: added, extra: rootSc ? extra : [], notes: notes, schemaUsed: !!rootSc, target: target, verified: verified };
  }
  return { format: format, parse: parse };
})();

const report = $input.first().json;
const nf = $('Normalize Uploaded Files').first().json;
let formatted_output;
try {
  const r = D2DFormat.format(String(nf.d2d_text ?? ''), nf.d2d_schema_text || null);
  formatted_output = {
    status: r.status,                                   // 'unchanged' or 'formatted'
    file_name: nf.json_file_name || 'd2d_output.json',
    schema_used: r.schemaUsed,
    fields_added_as_null: r.added,
    fields_not_in_schema_kept: r.extra.length,
    notes: r.notes,
    values_unchanged_check: 'passed',
    text: r.text,
  };
} catch (e) {
  formatted_output = { status: 'not_formatted', file_name: nf.json_file_name || null, error: String(e.message || e).slice(0, 300), text: null };
}
return [{ json: { ...report, formatted_output } }];
