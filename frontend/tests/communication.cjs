// Module 08 (Dec 2026): the wa.me link the template dialog opens. The API (backend/tests/test_communication_module_08.py) builds
// the same link; staff may edit the text, so the browser encodes it again with the same rules.
const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
const path = require('node:path');
const esbuild = require('esbuild');

const filename = path.join(process.cwd(), 'src/lib/whatsapp.ts');
const built = new Module(filename, module);
built.paths = module.paths;
built._compile(esbuild.buildSync({ entryPoints: [filename], bundle: true, platform: 'node', format: 'cjs', write: false }).outputFiles[0].text, filename);
const W = built.exports;

test('the whole text is encoded: & # + ? new lines and Marathi cannot change the link', () => {
  const text = 'नमस्कार Aarav,\n₹1,500 due & pay #1 + more? a=b';
  const link = new URL(W.waLink('98765 43210', text));
  assert.equal(link.origin + link.pathname, 'https://wa.me/919876543210');
  assert.deepEqual([...link.searchParams.keys()], ['text']);
  assert.equal(link.searchParams.get('text'), text);
  assert.ok(!/[ #\n]/.test(W.waLink('9876543210', text)));
});

test('numbers: 10 digits starting 6-9, with or without 91 / +91 / 0', () => {
  assert.deepEqual(['+91 98765-43210', '919876543210', '09876543210', '9876543210'].map((n) => W.waNumber(n)), Array(4).fill({ local: '9876543210', problem: null }));
  assert.equal(W.waNumber('').problem, 'missing');
  assert.equal(W.waNumber('5876543210').problem, 'invalid');
  assert.equal(W.waNumber('98765abc10').problem, 'invalid');
});
