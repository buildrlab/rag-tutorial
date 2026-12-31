// The offline lab in plain JavaScript, so the guide also works with no server at all.
// It mirrors app/chunking.py, app/providers.py, app/retrieval.py, app/support.py and app/evaluation.py.
// tests/test_browser_engine.py runs both versions on the same questions and fails if they disagree.
export const MIN_COVERAGE = 0.35;
const STOP = new Set(('a an the is are was were of to in on for with by what how when where who does do can i we our it and or be from this that my ' +
  'have has at as much many long should there any get if you your me us they them will would could may into out about after before ' +
  'happens happen need tell know give am been being so just then than also same still').split(' '));
const SUFFIXES = ['ations', 'ation', 'ings', 'ing', 'ies', 'ied', 'ed', 'es', 's', 'ly', 'y', 'e'];
const round = (value, places) => Math.round(value * 10 ** places) / 10 ** places;
const words = text => text.split(/\s+/).filter(Boolean);

export function stem(word) {
  if (!/^[\x00-\x7f]*$/.test(word) || /\d/.test(word)) return word;
  for (const suffix of SUFFIXES) {
    if (word.endsWith(suffix) && word.length - suffix.length >= 4) { word = word.slice(0, -suffix.length); break; }
  }
  return word.length > 4 && word.at(-1) === word.at(-2) ? word.slice(0, -1) : word;
}
export const terms = text => (text.toLowerCase().match(/[\p{L}\p{N}_-]+/gu) || []).filter(w => !STOP.has(w) && [...w].length > 1).map(stem);

// --- Chunking -------------------------------------------------------------------------------
export function windows(text, size, overlap) {
  const all = words(text), result = [];
  for (let start = 0; start < all.length; start += size - overlap) {
    result.push(all.slice(start, start + size).join(' '));
    if (start + size >= all.length) break;
  }
  return result;
}
function tableChunks(unit, size, overlap) {
  const lines = unit.split('\n').map(l => l.trim()).filter(Boolean);
  const rows = lines.flatMap((line, i) => line.split('|').length > 2 ? [i] : []);
  if (rows.length < 2 || rows.at(-1) - rows[0] !== rows.length - 1) return windows(unit, size, overlap);
  const before = lines.slice(0, rows[0]), header = lines[rows[0]];
  const body = lines.slice(rows[0] + 1, rows.at(-1) + 1).filter(row => /[^|\-: ]/.test(row));
  const heading = before.filter(l => l.startsWith('#')).slice(-1), prose = before.filter(l => !heading.includes(l));
  const notes = lines.slice(rows.at(-1) + 1).join(' ');
  const kept = body.length ? Math.max(...body.map(row => words([...heading, header, row].join('\n')).length)) : size + 1;
  if (kept > size) return windows(unit, size, overlap);
  const attach = Boolean(notes) && kept + words(notes).length <= size;
  const result = prose.length ? windows([...heading, ...prose].join('\n'), size, overlap) : [];
  result.push(...body.map(row => [...heading, header, row, ...(attach ? [notes] : [])].join('\n')));
  if (notes && !attach) result.push(...windows([...heading, notes].join('\n'), size, overlap));
  return result;
}
export function splitText(text, strategy = 'sections', size = 100, overlap = 15) {
  if (!(size >= 20 && size <= 400 && overlap >= 0 && overlap < size)) throw new Error('Use 20–400 words with overlap smaller than the chunk size.');
  if (strategy === 'fixed') return windows(text, size, overlap);
  const units = text.split(strategy === 'paragraphs' ? /\n\s*\n/ : /(?=^#{1,6} )/m), chunks = [];
  let pending = '';
  for (let unit of units) {
    unit = unit.trim();
    if (!unit) continue;
    if (strategy === 'sections') chunks.push(...windows(unit, size, overlap));
    else if (strategy === 'tables') chunks.push(...tableChunks(unit, size, overlap));
    else if (words(pending + ' ' + unit).length <= size) pending = (pending + '\n\n' + unit).trim();
    else {
      if (pending) chunks.push(pending);
      const pieces = windows(unit, size, overlap);
      chunks.push(...pieces.slice(0, -1));
      pending = pieces.at(-1);
    }
  }
  if (pending) chunks.push(pending);
  return chunks;
}

// --- Vectors --------------------------------------------------------------------------------
const primes = [];
for (let n = 2; primes.length < 64; n++) if (primes.every(p => n % p)) primes.push(n);
const fraction = x => ((x - Math.floor(x)) * 2 ** 32) >>> 0;
const K = primes.map(p => fraction(Math.cbrt(p))), H = primes.slice(0, 8).map(p => fraction(Math.sqrt(p)));
// crypto.subtle is asynchronous and missing on plain http pages, so this short SHA-256 is included.
export function sha256(text) {
  const input = new TextEncoder().encode(text), size = Math.ceil((input.length + 9) / 64) * 64;
  const data = new Uint8Array(size), view = new DataView(data.buffer), state = [...H], w = new Uint32Array(64);
  data.set(input); data[input.length] = 128; view.setUint32(size - 4, input.length * 8);
  const turn = (x, n) => (x >>> n) | (x << (32 - n));
  for (let block = 0; block < size; block += 64) {
    for (let i = 0; i < 64; i++) {
      if (i < 16) { w[i] = view.getUint32(block + i * 4); continue; }
      const a = w[i - 15], b = w[i - 2];
      w[i] = w[i - 16] + (turn(a, 7) ^ turn(a, 18) ^ (a >>> 3)) + w[i - 7] + (turn(b, 17) ^ turn(b, 19) ^ (b >>> 10));
    }
    let [a, b, c, d, e, f, g, h] = state;
    for (let i = 0; i < 64; i++) {
      const one = (h + (turn(e, 6) ^ turn(e, 11) ^ turn(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i]) | 0;
      const two = ((turn(a, 2) ^ turn(a, 13) ^ turn(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) | 0;
      [h, g, f, e, d, c, b, a] = [g, f, e, (d + one) | 0, c, b, a, (one + two) | 0];
    }
    [a, b, c, d, e, f, g, h].forEach((v, i) => { state[i] = (state[i] + v) | 0; });
  }
  const output = new DataView(new ArrayBuffer(32));
  state.forEach((v, i) => output.setInt32(i * 4, v));
  return new Uint8Array(output.buffer);
}
export function teachingVector(text, dimensions = 256) {
  const vector = new Array(dimensions).fill(0);
  for (const word of terms(text)) {
    const digest = sha256(word);
    vector[new DataView(digest.buffer).getUint32(0) % dimensions] += digest[4] % 2 ? 1 : -1;
  }
  const norm = Math.hypot(...vector) || 1;
  return vector.map(x => x / norm);
}

// --- Retrieval ------------------------------------------------------------------------------
const count = list => list.reduce((m, t) => m.set(t, (m.get(t) || 0) + 1), new Map());
const unique = list => [...new Set(list)].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
const ordered = scores => scores.map(([id, score], i) => [round(score, 6), i, id, score]).sort((a, b) => b[0] - a[0] || a[1] - b[1]).map(([, , id, score]) => [id, score]);
function rarityOf(lists) {
  const df = count(lists.flatMap(l => [...new Set(l)])), n = lists.length;
  return t => Math.log(1 + (n - (df.get(t) || 0) + .5) / ((df.get(t) || 0) + .5));
}
function bm25Parts(query, lists) {
  const average = lists.reduce((s, l) => s + l.length, 0) / Math.max(lists.length, 1) || 1, rarity = rarityOf(lists), wanted = unique(terms(query));
  return lists.map(list => {
    const tf = count(list);
    return wanted.filter(t => tf.has(t)).map(t => [t, rarity(t) * tf.get(t) * 2.5 / (tf.get(t) + 1.5 * (.25 + .75 * list.length / average))]);
  });
}
export function coverage(query, texts, lists) {
  const wanted = unique(terms(query)), rarity = rarityOf(lists), total = wanted.reduce((s, t) => s + rarity(t), 0);
  if (!total) return 0;
  return Math.max(0, ...texts.map(text => { const found = new Set(terms(text)); return wanted.filter(t => found.has(t)).reduce((s, t) => s + rarity(t), 0) / total; }));
}

export class Workbench {
  constructor(documents) { this.documents = documents; this.indexes = new Map(); }
  build(strategy, size, overlap) {
    const key = `${strategy}-${size}-${overlap}`;
    if (!this.indexes.has(key)) {
      this.indexes.set(key, this.documents.flatMap(doc => splitText(doc.text, strategy, size, overlap).map((text, i) => (
        { audience: 'public', page: 1, ...doc, id: `${doc.id}:${key}:${i}`, document_id: doc.id, text, chunk: i + 1, words: words(text).length, terms: terms(text), vector: teachingVector(text) }))));
    }
    return [`browser_${key}`, this.indexes.get(key)];
  }
  retrieve({ question, strategy = 'sections', size = 100, overlap = 15, method = 'hybrid', top_k = 3, scope = 'public', budget = 500, min_coverage = MIN_COVERAGE }) {
    const [collection, all] = this.build(strategy, size, overlap);
    const chunks = all.filter(c => c.audience === 'public' || scope === 'engineering'), byId = new Map(chunks.map(c => [c.id, c]));
    const lists = chunks.map(c => c.terms), parts = new Map(bm25Parts(question, lists).map((p, i) => [chunks[i].id, p]));
    const lexical = ordered(chunks.filter(c => parts.get(c.id).length).map(c => [c.id, parts.get(c.id).reduce((s, p) => s + p[1], 0)]));
    let dense = [];
    if (method !== 'keyword') {
      const query = teachingVector(question);
      // Qdrant stores 32-bit numbers; anything smaller than that precision is a zero, not a match.
      dense = ordered(chunks.map(c => [c.id, c.vector.reduce((s, x, i) => s + x * query[i], 0)]).filter(p => p[1] > 1e-7)).slice(0, 20);
    }
    const fused = new Map();
    for (const ranking of [lexical.slice(0, 20), dense]) ranking.forEach(([id], i) => fused.set(id, (fused.get(id) || 0) + 1 / (61 + i)));
    const ranked = (method === 'keyword' ? lexical : method === 'vector' ? dense : ordered(chunks.filter(c => fused.has(c.id)).map(c => [c.id, fused.get(c.id)]))).filter(([id]) => parts.get(id).length);
    const place = (ranking, id) => ranking.findIndex(p => p[0] === id) + 1 || null;
    const selected = ranked.slice(0, top_k).map(([id, score]) => {
      const { terms: _, vector: __, ...chunk } = byId.get(id);
      return { ...chunk, score: round(score, 5), keyword_rank: place(lexical, id), vector_rank: place(dense, id),
        matches: parts.get(id).toSorted((a, b) => round(b[1], 6) - round(a[1], 6)).map(([term, s]) => ({ term, score: round(s, 3) })) };
    });
    const evidence = []; let used = 0;
    for (const c of selected) if (used + c.words <= budget) { evidence.push(c); used += c.words; }
    const covered = coverage(question, evidence.map(c => c.text), lists), refused = evidence.length > 0 && covered < min_coverage;
    return { collection, chunks_total: all.length, candidates: selected, evidence: refused ? [] : evidence, closest: refused ? evidence.slice(0, 1) : [],
      coverage: round(covered, 3), min_coverage, refused, ranking: { keyword: lexical.slice(0, 5), vector: dense.slice(0, 5) }, method };
  }
}

// --- Citation support -----------------------------------------------------------------------
const NUMBER_WORDS = Object.fromEntries('zero one two three four five six seven eight nine ten eleven twelve'.split(' ').map((w, i) => [w, String(i)]));
function numbers(text) {
  return new Set([...(text.match(/\d+(?:[.,]\d+)*/g) || []).map(n => n.replaceAll(',', '')), ...(text.toLowerCase().match(/[a-z]+/g) || []).filter(w => w in NUMBER_WORDS).map(w => NUMBER_WORDS[w])]);
}
export function checkSupport(answer, passages) {
  const text = answer.replace(/([.!?])((?:\s*\[\d+\])+)/g, '$2$1');
  return text.split(/(?<=[.!?])\s+|\n+/).map(s => s.trim()).filter(s => terms(s.replace(/\[\d+\]/g, '')).length).map(sentence => {
    const citations = [...sentence.matchAll(/\[(\d+)\]/g)].map(m => Number(m[1])), claim = sentence.replace(/\[\d+\]/g, '');
    const known = citations.filter(n => n >= 1 && n <= passages.length).map(n => passages[n - 1]), source = known.join(' ');
    const wanted = new Set(terms(claim)), found = new Set(terms(source)), sourceNumbers = numbers(source);
    const missing = [...numbers(claim)].filter(n => !sourceNumbers.has(n)).sort(), overlap = [...wanted].filter(t => found.has(t)).length / wanted.size;
    const [status, reason] = !citations.length ? ['uncited', 'No source is cited for this sentence.']
      : known.length !== citations.length ? ['invalid', 'It cites a passage that was never supplied.']
      : missing.length ? ['unsupported', `Not in the cited passage: ${missing.join(', ')}.`]
      : overlap < .5 ? ['weak', 'Most of its words do not appear in the cited passage. Read both.']
      : ['matched', 'Its numbers and most of its words appear in the cited passage.'];
    return { sentence, citations, status, reason, overlap: round(overlap, 2) };
  });
}

// --- Evaluation -----------------------------------------------------------------------------
function summarise(rows) {
  const yes = rows.filter(r => r.expected), no = rows.filter(r => !r.expected), mean = f => yes.length ? yes.reduce((s, r) => s + f(r), 0) / yes.length : null;
  return { cases: rows.length, answerable: yes.length, unanswerable: no.length, hit_at_k: mean(r => Number(r.hit)), mrr: mean(r => r.reciprocal_rank),
    wrongly_refused: yes.filter(r => r.empty_result).length, wrongly_answered: no.filter(r => !r.empty_result).length };
}
export function evaluate(bench, cases, settings = {}) {
  const rows = cases.map(item => {
    const result = bench.retrieve({ ...settings, question: item.question, scope: item.scope || 'public' });
    const retrieved = [...new Set(result.evidence.map(c => c.document_id))], rank = item.expected ? retrieved.indexOf(item.expected) + 1 : 0;
    return { ...item, retrieved, hit: item.expected ? rank > 0 : null, reciprocal_rank: rank ? 1 / rank : 0, empty_result: !retrieved.length, coverage: result.coverage };
  });
  const group = key => Object.fromEntries([...new Set(rows.map(r => r[key]))].map(value => [value, summarise(rows.filter(r => r[key] === value))]));
  return { rows, ...summarise(rows), by_split: group('split'), by_kind: group('kind') };
}

// --- The same answers the FastAPI routes give, for the version with no server ------------------
export function localApi(documents, cases, name = 'Northstar sample') {
  const bench = new Workbench(documents);
  return {
    health: () => ({ status: 'ok', provider: 'offline', embedding_model: 'lexical-hash-v2', generation_model: 'extractive-evidence', documents: documents.length,
      vector_store: 'in this browser tab', ocr_available: false, corpus: { kind: 'sample', name, skipped: [] }, data_leaves_machine: false }),
    chunks: b => { const chunks = splitText(b.text, b.strategy, b.size, b.overlap); return { chunks, word_counts: chunks.map(c => words(c).length) }; },
    query: b => {
      const start = performance.now(), result = bench.retrieve(b), e = result.evidence;
      const answer = e.length ? 'Retrieved evidence (no language model is running):\n\n' + e.map((c, i) => `[${i + 1}] ${c.text}`).join('\n\n')
        : 'I could not find an answer to that in these documents. Try the wording the documents use, or add a source that covers it.';
      const ms = round(performance.now() - start, 1);
      return { ...result, answer, usage: {}, abstained: !e.length, citation_ids_valid: true, citations_present: e.length > 0, support: [], retrieval_ms: ms, total_ms: ms, provider: 'offline', context_words: e.reduce((s, c) => s + c.words, 0) };
    },
    compare: b => ({ question: b.question, methods: Object.fromEntries(['keyword', 'vector', 'hybrid'].map(method => [method, bench.retrieve({ ...b, method })])) }),
    support: b => ({ sentences: checkSupport(b.answer, b.passages) }),
    evaluate: b => ({ ...evaluate(bench, cases, b), note: 'A small synthetic retrieval benchmark, not answer accuracy. Refusing more often lowers wrong answers and raises wrong refusals; there is no setting that fixes both.' }),
  };
}
