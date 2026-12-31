// Prints the browser engine's results as JSON for tests/test_browser_engine.py to compare with Python.
import { readFileSync } from 'node:fs';
import { Workbench, checkSupport, evaluate, sha256, splitText, terms } from '../web/engine.js';
const read = name => JSON.parse(readFileSync(new URL(`../data/${name}.json`, import.meta.url), 'utf8'));
const input = JSON.parse(readFileSync(0, 'utf8')), bench = new Workbench(read('documents')), cases = read('evaluation');
const slim = r => ({ order: r.candidates.map(c => [c.document_id, c.chunk]), evidence: r.evidence.length, coverage: r.coverage, refused: r.refused, matches: r.candidates.map(c => c.matches) });
console.log(JSON.stringify({
  hash: Buffer.from(sha256('é'.repeat(70))).toString('hex'),
  terms: terms(input.text),
  chunks: input.chunking.map(([text, strategy, size, overlap]) => splitText(text, strategy, size, overlap)),
  retrieval: input.retrieval.map(settings => cases.map(c => slim(bench.retrieve({ ...settings, question: c.question, scope: c.scope })))),
  summary: (({ rows, ...rest }) => rest)(evaluate(bench, cases, {})),
  support: input.support.map(([answer, passages]) => checkSupport(answer, passages)),
}));
