// Module 06 (Dec 2026): what the status screen offers. The API (backend/tests/test_student_lifecycle_module_06.py) stays the authority.
const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
const path = require('node:path');
const esbuild = require('esbuild');

const filename = path.join(process.cwd(), 'src/lib/lifecycle.ts');
const built = new Module(filename, module);
built.paths = module.paths;
built._compile(esbuild.buildSync({ entryPoints: [filename], bundle: true, platform: 'node', format: 'cjs', write: false }).outputFiles[0].text, filename);
const L = built.exports;

test('staff can stop an Active student and nothing else', () => {
  assert.deepEqual(L.nextStatuses('Active', false), ['Inactive', 'Completed', 'Dropout']);
  for (const s of ['Inactive', 'Completed', 'Dropout', 'Left']) assert.deepEqual(L.nextStatuses(s, false), []);
});

test('the Admin restores and corrects, also a legacy record; Left is never offered', () => {
  assert.deepEqual(L.nextStatuses('Inactive', true), ['Active', 'Completed', 'Dropout']);
  assert.deepEqual(L.nextStatuses('Dropout', true), ['Active', 'Inactive', 'Completed']);
  assert.deepEqual(L.nextStatuses('Left', true), ['Active', 'Inactive', 'Completed', 'Dropout']);
  for (const s of L.STATUSES) assert.ok(!L.nextStatuses(s, true).includes('Left'));
});

test('legacy label, reason length and batch changes', () => {
  assert.equal(L.statusLabel('Left'), 'Left (legacy)');
  assert.equal(L.statusLabel('Dropout'), 'Dropout');
  assert.deepEqual(['', '    a', 'abcd ', 'abcde'].map(L.reasonOk), [false, false, false, true]);
  assert.deepEqual(L.STATUSES.filter(L.canChangeBatch), ['Active', 'Completed', 'Left']);
  assert.deepEqual(L.STATUSES.filter((s) => L.canRemoveFromBatch(s, null)), ['Completed', 'Left']);
  assert.ok(!L.canRemoveFromBatch('Completed', '2026-12-22T10:00:00Z'));
});
